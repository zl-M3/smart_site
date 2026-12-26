/* 智慧工地大屏 · 统一数据适配层（data-provider.js）
 * 职责：
 * 1. 模块级 MOCK_FLAGS 开关与异步 Mock JSON 拉取（与真实接口走同一 Promise 链路）；
 * 2. 真实接口封装：/api/status、/api/alerts、/api/alerts/summary、PUT /api/alerts/{event_id}/closure；
 * 3. 告警闭环以服务端事件库为唯一真相源；内存缓存按时间戳与本地写序防轮询/保存竞态；
 * 4. 「纯净验收模式」开关：关闭全部模拟展示，未接入模块显示「数据接入中」占位。
 */
(function () {
  'use strict';

  // 旧版本地闭环只用于显式迁移，服务端现有处置不得被覆盖
  var LEGACY_CLOSURE_KEY = 'cs_dashboard_closure_v1';
  var PURE_MODE_KEY = 'cs_dashboard_pure_mode_v1';

  const DEMO_MODE = false;
  var MOCK_FLAGS = {
    labor: DEMO_MODE,
    env: DEMO_MODE,
    machine: DEMO_MODE,
    risk: DEMO_MODE,
    progress: DEMO_MODE,
    ai: false // AI 视频与告警永远优先使用真实数据
  };

  var mockCache = null;
  // event_id -> 处置状态；通过服务端时间戳拒绝过期响应。
  var closureCache = Object.create(null);

  function getPureMode() {
    try { return window.localStorage.getItem(PURE_MODE_KEY) === '1'; } catch (e) { return false; }
  }

  function setPureMode(on) {
    try { window.localStorage.setItem(PURE_MODE_KEY, on ? '1' : '0'); } catch (e) { /* 隐私模式下降级为内存态 */ }
  }

  // 仅在用户主动迁移时读取旧版本记录，服务端已有处置优先。
  function getLegacyClosureRecords() {
    try {
      var obj = JSON.parse(window.localStorage.getItem(LEGACY_CLOSURE_KEY) || '{}');
      if (!obj || typeof obj !== 'object') return [];
      return Object.keys(obj).filter(function (id) {
        var rec = obj[id];
        return rec && typeof rec === 'object' && (rec.status || rec.operator || rec.note);
      }).map(function (id) {
        var rec = obj[id];
        return { event_id: id, status: normalizeStatus(rec.status),
          operator: textOf(rec.operator).slice(0, 40), note: textOf(rec.note).slice(0, 300) };
      });
    } catch (e) { return []; }
  }

  function getLegacyClosureInfo() {
    return { count: getLegacyClosureRecords().length };
  }

  async function importLegacyClosures() {
    var records = getLegacyClosureRecords();
    var result = { imported: 0, skipped: 0, missing: 0 };
    for (var i = 0; i < records.length; i += 100) {
      var data = await fetchJson('/api/alerts/closure/import', {
        method: 'POST',
        headers: { 'Accept': 'application/json', 'Content-Type': 'application/json' },
        body: JSON.stringify(records.slice(i, i + 100))
      });
      Object.keys(result).forEach(function (key) { result[key] += Number(data[key]) || 0; });
    }
    return result;
  }

  // 按北京时间（Asia/Shanghai）计算当天自然日区间；结束取 23:59:59.999 以适配后端 <= 闭区间
  function getTodayRange() {
    var ymd;
    try {
      ymd = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
    } catch (e) {
      ymd = new Date().toLocaleDateString('sv-SE');
    }
    return {
      ymd: ymd,
      start: ymd + 'T00:00:00+08:00',
      end: ymd + 'T23:59:59.999+08:00'
    };
  }

  function fetchJson(url, options) {
    var opts = Object.assign({ cache: 'no-store', headers: { 'Accept': 'application/json' } }, options || {});
    return fetch(url, opts).then(function (res) {
      if (!res) throw new Error('网络响应为空');
      return res.text().then(function (text) {
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (e) { /* 非 JSON 响应 */ }
        if (!res.ok) {
          var detail = data && (data.error || data.detail || data.message || data.msg);
          if (detail) throw new Error(String(detail));
          var clean = (text || '').replace(/\s+/g, ' ').slice(0, 120);
          throw new Error('HTTP ' + res.status + (clean ? ' · ' + clean : ''));
        }
        return data;
      });
    });
  }

  function fetchStatus() {
    return fetchJson('/api/status');
  }

  function normalizeStatus(st) {
    return (st === 'processing' || st === 'closed') ? st : 'unprocessed';
  }

  function textOf(v) {
    return v == null ? '' : String(v);
  }

  // 兼容后端字段：closure_status/closure_operator/closure_note/closure_updated_at
  // 以及 PUT 返回体 { event_id, status, operator, note, updated_at }
  function normalizeClosure(rec) {
    var r = rec || {};
    var statusRaw = r.closure_status != null ? r.closure_status : r.status;
    var operatorRaw = r.closure_operator != null ? r.closure_operator : r.operator;
    var noteRaw = r.closure_note != null ? r.closure_note : r.note;
    var timeRaw = r.closure_updated_at != null ? r.closure_updated_at
      : (r.updated_at != null ? r.updated_at : r.updatedAt);
    return {
      status: normalizeStatus(statusRaw),
      operator: textOf(operatorRaw),
      note: textOf(noteRaw),
      updatedAt: textOf(timeRaw)
    };
  }

  function timeMs(v) {
    if (!v) return 0;
    var n = Date.parse(String(v));
    return isNaN(n) ? 0 : n;
  }

  // 从 /api/status（alerts、live.alerts）、/api/alerts 响应同步内存闭环缓存
  // 只接受不早于当前缓存时间戳的数据，防止旧轮询响应覆盖新保存结果
  function rememberClosureRecords(items) {
    if (!Array.isArray(items)) return;
    items.forEach(function (it) {
      if (!it || it.event_id == null || it.event_id === '') return;
      var id = String(it.event_id);
      var rec = normalizeClosure(it);
      var prev = closureCache[id];
      if (prev) {
        var incomingMs = timeMs(rec.updatedAt);
        var cachedMs = timeMs(prev.updatedAt);
        if (incomingMs < cachedMs || (incomingMs === cachedMs && rec.updatedAt < prev.updatedAt)) return;
      }
      closureCache[id] = rec;
    });
  }

  // 传入告警对象时优先读内存缓存，其次读对象自带闭环字段；传入 event_id 时仅读缓存
  function getClosureRecord(ref) {
    var id = (ref && typeof ref === 'object' && ref.event_id != null)
      ? String(ref.event_id)
      : (ref != null ? String(ref) : '');
    if (!id) return { status: 'unprocessed', operator: '', note: '', updatedAt: '' };
    var cached = closureCache[id];
    if (cached) {
      return { status: cached.status, operator: cached.operator, note: cached.note, updatedAt: cached.updatedAt };
    }
    if (ref && typeof ref === 'object') return normalizeClosure(ref);
    return { status: 'unprocessed', operator: '', note: '', updatedAt: '' };
  }

  // 仅在服务端 PUT 成功后写入缓存；失败时不改动缓存与界面状态
  function saveClosureRecord(eventId, patch) {
    var id = eventId == null ? '' : String(eventId).trim();
    if (!id) return Promise.reject(new Error('缺少记录编号，无法保存处置状态'));
    var body = {
      status: normalizeStatus(patch && patch.status),
      operator: String(patch && patch.operator != null ? patch.operator : '').slice(0, 40),
      note: String(patch && patch.note != null ? patch.note : '').slice(0, 300)
    };
    return fetchJson('/api/alerts/' + encodeURIComponent(id) + '/closure', {
      method: 'PUT',
      headers: { 'Accept': 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (res) {
      if (!res || typeof res !== 'object') throw new Error('服务端未返回处置结果');
      var rec = normalizeClosure({
        status: res.status,
        operator: res.operator,
        note: res.note,
        updated_at: res.updated_at
      });
      closureCache[id] = rec;
      return {
        eventId: id,
        status: rec.status,
        operator: rec.operator,
        note: rec.note,
        updatedAt: rec.updatedAt
      };
    });
  }

  function toCount(v) {
    var n = Number(v);
    return isFinite(n) && n >= 0 ? n : 0;
  }

  // 服务端 SQL 直出的全量统计，不受任何分页/4000 条上限影响
  function fetchClosureSummary(start, end) {
    var params = new URLSearchParams();
    if (start) params.set('start', start);
    if (end) params.set('end', end);
    return fetchJson('/api/alerts/summary?' + params.toString()).then(function (data) {
      var s = data || {};
      var out = {
        total: toCount(s.total),
        unprocessed: toCount(s.unprocessed),
        processing: toCount(s.processing),
        closed: toCount(s.closed)
      };
      var rateValue = out.total > 0 ? Math.round((out.closed / out.total) * 1000) / 10 : null;
      out.rateValue = rateValue;
      out.rateText = rateValue == null ? '--' : rateValue.toFixed(rateValue % 1 === 0 ? 0 : 1) + '%';
      return out;
    });
  }

  function fetchTodaySummary() {
    var range = getTodayRange();
    return fetchClosureSummary(range.start, range.end).then(function (summary) {
      return { summary: summary, range: range };
    });
  }

  function loadMock(force) {
    if (mockCache && !force) return Promise.resolve(mockCache);
    return fetchJson('/dashboard/mock/overview.mock.json').then(function (data) {
      mockCache = data;
      return data;
    });
  }

  // 叠加极小的确定性波动使演示曲线有呼吸感（幅度严格控制，不改变告警等级）
  function jitter(base, amplitude, periodMs, seed) {
    return base + Math.sin(Date.now() / periodMs + (seed || 0)) * amplitude;
  }

  function getMockViewData() {
    return loadMock(false).then(function (raw) {
      var clone = JSON.parse(JSON.stringify(raw));
      clone.updatedAt = new Date().toISOString();
      if (clone.environment) {
        clone.environment.pm10 = Math.round(jitter(clone.environment.pm10, 4, 26000, 0));
        clone.environment.pm25 = Math.round(jitter(clone.environment.pm25, 2, 32000, 1));
        clone.environment.noiseDb = Math.round(jitter(clone.environment.noiseDb, 2, 21000, 2));
      }
      return {
        flags: MOCK_FLAGS,
        pureMode: getPureMode(),
        data: clone
      };
    });
  }

  window.DashboardData = {
    MOCK_FLAGS: MOCK_FLAGS,
    isDemoMode: function () { return DEMO_MODE; },
    getPureMode: getPureMode,
    setPureMode: setPureMode,
    getLegacyClosureInfo: getLegacyClosureInfo,
    importLegacyClosures: importLegacyClosures,
    getTodayRange: getTodayRange,
    fetchJson: fetchJson,
    fetchStatus: fetchStatus,
    fetchClosureSummary: fetchClosureSummary,
    fetchTodaySummary: fetchTodaySummary,
    rememberClosureRecords: rememberClosureRecords,
    getClosureRecord: getClosureRecord,
    saveClosureRecord: saveClosureRecord,
    getMockViewData: getMockViewData
  };
})();
