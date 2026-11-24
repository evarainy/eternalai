import { createHash, randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { pathToFileURL } from 'node:url';
import { InteropError, MessageMergeIndex, normalizeHistoryPage } from 'emobile-interop';
import { createNodeClient } from 'emobile-interop/node-runtime';

const BUFFER_SIZE = 512;
const HISTORY_ROW_ERRORS = new Set([
  'INVALID_APPLICATION_JSON', 'INVALID_HISTORY_RECORD', 'INVALID_HISTORY_PAYLOAD',
  'INVALID_HISTORY_EXTRA', 'INVALID_HISTORY_SENDER',
]);
const HISTORY_ENTITIES = { lt: '<', gt: '>', nbsp: ' ', amp: '&', quot: '"', apos: "'" };

function historyRecord(record) {
  let payload = record?.opBody;
  if (typeof payload === 'string') {
    try { payload = JSON.parse(payload); }
    catch {
      // Match SDK 0.2.3's second parse path, without decoding entities in already-valid JSON.
      const decoded = payload.replace(/&(lt|gt|nbsp|amp|quot|apos);/g, (_, key) => HISTORY_ENTITIES[key]);
      try { payload = JSON.parse(decoded); }
      catch { return record; }
    }
  }
  // Native live decoding treats an empty extra exactly like an omitted extra.
  return payload?.extra === '' ? { ...record, opBody: { ...payload, extra: {} } } : record;
}

function projectHistory(raw, context) {
  if (!Array.isArray(raw?.history)) throw new InteropError('INVALID_HISTORY_PAGE');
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

function panelHistoryReader(client) {
  const onRawPage = new WeakMap();
  const history = client.history.bind(client);
  // SDK 0.2.6's historyPage passes the same options through to history().
  client.history = async (options) => {
    const raw = await history(options);
    onRawPage.get(options)?.(raw);
    return raw;
  };
  return async (options, context) => {
    let raw;
    onRawPage.set(options, (page) => { raw = page; });
    try {
      return { ...await client.historyPage(options), omitted: 0, emptyExtras: 0 };
    } catch (error) {
      // Retain the existing legacy-row compatibility on the same response.
      if (raw === undefined || !(error instanceof InteropError) || !HISTORY_ROW_ERRORS.has(error.code)) throw error;
      return projectHistory(raw, context);
    } finally {
      onRawPage.delete(options);
    }
  };
}

class Connection {
  phase = 'starting';
  generation = randomUUID();
  sequence = 0;
  events = [];
  waiters = new Set();
  targets = new Map();
  senderNames = new Map();
  avatarRequests = new Map();
  replyTargets = new Map();
  pairedSends = new Map();
  disposed = false;
  challenge = null;
  proof = null;
  busy = null;
  unlisten = null;
  unstatus = null;
  anonymous = 0;

  constructor(config, site, expiresAt, onExpire, connection) {
    this.config = config;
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
    this.senderNames.clear();
    this.avatarRequests.clear();
    this.replyTargets.clear();
    this.pairedSends.clear();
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
      this.client = await createNodeClient(this.config.sdk, this.config.runtime);
      this.readPanelHistory = panelHistoryReader(this.client);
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
      const sentPair = message.direction === 'outgoing' && !message.isGroup
        ? message.idAliases.map((id) => this.pairedSends.get(JSON.stringify([message.conversationId, id]))).find(Boolean)
        : undefined;
      const item = this.project(sentPair ? { ...message, conversationId: sentPair } : message);
      if (!item) return;
      const key = this.targetKey(item.targetId, item.isGroup);
      if (!this.targets.has(key)) {
        this.targets.set(key, {
          targetId: item.targetId, isGroup: item.isGroup, title: item.isGroup ? '旧群聊' : '旧联系人',
          personKey: null, timestamp: null, unresolved: true,
        });
      }
      const sequence = ++this.sequence;
      this.events.push({ sequence, item });
      if (this.events.length > BUFFER_SIZE) this.events.shift();
      this.wake();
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

  directPeerId(targetId) {
    if (!targetId.includes(',')) return targetId;
    const pair = /^(\d+),(\d+)$/u.exec(targetId);
    if (!pair) return null;
    const self = String(this.proof.messageUserId);
    if (pair[1] === self) return pair[2];
    return pair[2] === self ? pair[1] : null;
  }

  remember(items) {
    return items.map(({ targetId, isGroup, title, personKey, timestamp }) => {
      const item = { targetId, isGroup, title, personKey, timestamp };
      const avatarContactId = isGroup ? null : this.directPeerId(targetId);
      if (avatarContactId) item.avatarGeneration = this.generation;
      this.targets.set(this.targetKey(targetId, isGroup), { ...item, avatarContactId });
      return item;
    });
  }

  project(message) {
    if (!message.conversationId || !['text', 'business', 'unsupported-private'].includes(message.kind)) return null;
    const item = this.merge.observe(message);
    const opaque = (key) => createHash('sha256').update(this.generation).update(key).digest('hex');
    const time = message.sendTime == null ? null : this.site.messageTime(message.sendTime);
    const key = item.key ? opaque(item.key) : 'unkeyed:' + ++this.anonymous;
    const targetId = message.conversationId;
    const isGroup = Boolean(message.isGroup);
    const senderId = message.senderId ?? null;
    const outgoing = message.direction === 'outgoing';
    this.replyTargets.set(key, this.targetKey(targetId, isGroup));
    if (this.replyTargets.size > 10_000) this.replyTargets.delete(this.replyTargets.keys().next().value);
    return {
      key,
      originalId: message.logicalId ?? message.id ?? null,
      aliases: message.idAliases ?? [],
      mergedKeys: item.mergedKeys.map(opaque),
      targetId, isGroup, senderId, outgoing,
      senderIsPeer: !isGroup && !outgoing && senderId !== null && senderId === this.directPeerId(targetId),
      timestamp: time ?? null, receivedAt: Date.now(),
      text: message.kind === 'text' && typeof message.content === 'string' ? message.content : null,
      kind: message.kind === 'unsupported-private' ? 'private' : message.objectName ?? message.kind,
    };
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

  async read(op, request, signal) {
    this.requireReady();
    const generation = this.generation;
    let result;
    if (op === 'events') {
      const gap = () => request.generation !== this.generation
        || request.sequence > this.sequence
        || request.sequence < this.sequence - this.events.length;
      if (!gap() && request.sequence === this.sequence) {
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
      const sequence = this.sequence;
      const items = gap() || this.phase !== 'ready' ? [] : this.events
        .filter(event => event.sequence > request.sequence).map(event => event.item);
      const events = await this.nameGroupSenders(items);
      if (generation !== this.generation || this.phase !== 'ready') return { ...this.state(), gap: true, events: [] };
      return { ...this.state(), sequence, gap: gap(), events: gap() ? [] : events };
    }
    if (op === 'avatar') {
      const { targetId } = request;
      const target = this.targets.get(this.targetKey(targetId, false));
      if (request.generation !== generation || target?.avatarGeneration !== generation) {
        throw new InteropError('EMOBILE_TARGET_NOT_VISIBLE');
      }
      const { avatarContactId } = target;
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
      console.info('im stage=avatar source=emobile result=%s', image ? 'read' : 'absent');
      result = { avatar: image && { mimeType: image.mimeType, data: Buffer.from(image.bytes).toString('base64') } };
    } else if (op === 'conversations') {
      const raw = request.cursor === undefined ? await this.client.conversations()
        : await this.client.conversationPage({ lasttime: request.cursor });
      this.requireReady();
      if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
      const page = await this.site.conversations(this.client, raw, this.owner.tenantId);
      this.requireReady();
      if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
      result = { items: this.remember(page.items), nextCursor: advancing(page.nextCursor, request.cursor) };
    } else if (op === 'search') {
      const raw = await this.client.directory('searchUsersAndGroups', { keyword: request.query });
      const items = await this.site.contacts(this.client, raw, this.owner.tenantId);
      this.requireReady();
      if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
      result = { items: this.remember(items) };
    } else if (op === 'peer') {
      const { personKey } = request;
      const known = [...this.targets.values()].filter(target => !target.isGroup && target.personKey === personKey);
      const peer = known.length === 1 ? known[0] : null;
      const lookup = !known.length && this.site.resolvePerson
        ? await this.site.resolvePerson(this.client, personKey, this.owner.tenantId) : null;
      const resolved = peer ?? lookup?.target ?? (!known.length && !lookup
        ? await this.site.target(this.client, { targetId: personKey, isGroup: false }, this.owner.tenantId) : null);
      this.requireReady();
      if (generation !== this.generation) throw new InteropError('EMOBILE_CONNECTION_CHANGED');
      result = resolved && !resolved.isGroup && resolved.personKey === personKey
        ? { items: this.remember([resolved]) } : { items: [], newOnly: lookup?.newOnly === true };
    } else if (op === 'history' || op === 'routeHistory' || op === 'send' || op === 'authorizeSend' || op === 'resolve') {
      const { targetId, isGroup } = request;
      const target = this.targets.get(this.targetKey(targetId, isGroup));
      if (!target) throw new InteropError('EMOBILE_TARGET_NOT_VISIBLE');
      if (op === 'send' || op === 'authorizeSend') {
        if (request.generation !== this.generation) throw new InteropError('EMOBILE_CONNECTION_CHANGED');
        if (request.replyKey && this.replyTargets.get(request.replyKey) !== this.targetKey(targetId, isGroup)) {
          throw new InteropError('EMOBILE_REPLY_UNVERIFIED');
        }
        const sendTargetId = isGroup ? targetId : this.directPeerId(targetId);
        if (sendTargetId === null) throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
        if (op === 'send') {
          const { text, messageId } = request;
          result = { ...this.client.sendText({ targetId: sendTargetId, isGroup, text, messageId }), text };
          if (sendTargetId !== targetId) {
            this.pairedSends.set(JSON.stringify([sendTargetId, result.messageId]), targetId);
            if (this.pairedSends.size > 10_000) this.pairedSends.delete(this.pairedSends.keys().next().value);
          }
          console.info('im stage=send source=emobile result=queued code=-');
        } else {
          if (isGroup) {
            if (await this.site.canSendGroup?.(this.client, targetId, this.owner.tenantId) !== true) {
              throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
            }
          } else {
            const peer = await this.site.target(this.client, { targetId: sendTargetId, isGroup }, this.owner.tenantId);
            if (peer?.targetId !== sendTargetId || peer.isGroup) throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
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
        result = { items: projected ? this.remember([{ ...projected, targetId, isGroup }]) : [] };
      } else {
        const historyTargetId = op === 'history' && !isGroup ? this.directPeerId(targetId) : targetId;
        if (historyTargetId === null) throw new InteropError('EMOBILE_TARGET_NOT_VISIBLE');
        const options = { targetId: historyTargetId, isGroup };
        if (request.cursor !== undefined) options.lastTime = request.cursor;
        const identity = this.client.messageIdentity();
        const selfUserId = identity.mode === 'main-account' ? identity.messageUserId : identity.httpBaseUserId;
        const profile = this.config.sdk.wireProfile;
        const context = { targetId: historyTargetId, isGroup, selfUserId, pageSize: 20,
          profile: profile?.textType ? profile : undefined };
        const history = op === 'history' ? await this.readPanelHistory(options, context) : await this.client.history(options);
        this.requireReady();
        if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
        const nativePage = op === 'history' ? history : projectHistory(history, context);
        const page = historyTargetId === targetId ? nativePage
          : { ...nativePage, items: nativePage.items.map(item => ({ ...item, conversationId: targetId })) };
        const facts = request.cursor === undefined && page.omitted === 0
          ? await this.site.historyFacts(this.client, { targetId, isGroup }, page) : null;
        this.requireReady();
        if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
        const projected = page.items.map(item => this.project(item)).filter(Boolean);
        const items = op === 'routeHistory'
          ? projected.concat(this.events.map(event => event.item).filter(item => !item.isGroup && item.targetId === targetId))
          : await this.nameGroupSenders(projected);
        this.requireReady();
        if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
        console.info('im stage=%s source=emobile result=read items=%d empty_extra=%d omitted=%d target=%s',
          op, items.length, page.emptyExtras, page.omitted, isGroup ? 'group' : historyTargetId === targetId ? 'direct' : 'pair');
        result = {
          items,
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
    response.on('close', () => cancellation.abort());
    try {
      const chunks = [];
      for await (const chunk of request) chunks.push(chunk);
      const { scope, expiresAt, op, ...args } = JSON.parse(Buffer.concat(chunks));
      let session = connections.get(scope);
      if (args.connection && args.connection !== session?.connection) {
        throw new InteropError('EMOBILE_BINDING_CHANGED');
      }
      if (session && expiresAt && op !== 'status') session.extend(expiresAt);
      let result = idle;
      if (op === 'invalidate') {
        connections.delete(scope);
        session?.expire();
      } else if (op === 'start' || op === 'restart') {
        if ((!session || session.disposed || op === 'restart' && !session.busy) && expiresAt > Date.now()) {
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
