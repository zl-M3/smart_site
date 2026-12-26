/* 智慧工地综合驾驶舱 · 主入口 app.js
 * 视图：综合态势（默认） / AI 安全监控 / 算法实力
 * 原则：只在 dashboard/ 目录内工作；AI 视频与告警走真实接口；模拟业务走 data-provider.js；
 *       列表增量渲染不重置滚动；训练曲线按数据签名刷新；告警闭环以服务端 API 为准。
 */
(function () {
  'use strict';

  var D = window.DashboardData;
  var $ = function (id) { return document.getElementById(id); };

  function setText(target, text) {
    var el = typeof target === 'string' ? $(target) : target;
    if (!el) return;
    var s = text == null ? '' : String(text);
    if (el.textContent !== s) el.textContent = s;
  }

  function makeEl(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = String(text);
    return el;
  }

  function clearEl(el) {
    if (!el) return;
    while (el.firstChild) el.removeChild(el.firstChild);
  }

  function isFiniteNumber(v) { return v != null && v !== '' && isFinite(Number(v)); }

  function pct(v) { return isFiniteNumber(v) ? (Number(v) * 100).toFixed(1) + '%' : '--'; }
  function fmtMap(v) { return isFiniteNumber(v) ? Number(v).toFixed(4) : '--'; }
  function fmtMap3(v) { return isFiniteNumber(v) ? Number(v).toFixed(3) : '--'; }
  function fmtConf(v) { return isFiniteNumber(v) ? Number(v).toFixed(2) : '-'; }

  var ALERT_LABELS = {
    PPE_NO_HARDHAT: '未佩戴安全帽',
    PPE_NO_SAFETY_VEST: '未穿反光背心',
    ZONE_OUT: '人员越界',
    FIRE_SMOKE: '烟火告警'
  };

  function alertLabel(a) {
    var t = a && (a.alert_type || a.type);
    if (t && ALERT_LABELS[t]) return ALERT_LABELS[t];
    var cls = String((a && a.class) || '').toUpperCase();
    if (cls === 'NO-HARDHAT') return '未佩戴安全帽';
    if (cls === 'NO-SAFETY VEST' || cls === 'NO-SAFETY VEST'.replace(' ', '')) return '未穿反光背心';
    if (cls === 'FIRE') return '火焰告警';
    if (cls === 'SMOKE') return '烟雾告警';
    return ALERT_LABELS[a && a.status] || String(t || (a && a.label) || '安全告警');
  }

  function alertLevel(a) {
    var t = String((a && (a.alert_type || a.type || a.class)) || '');
    return (t === 'FIRE_SMOKE' || t === 'ZONE_OUT' || t === 'PPE_NO_HARDHAT' || t === 'NO-Hardhat' || t === 'NO_Hardhat') ? 'danger' : 'warn';
  }

  function eventKey(ev) {
    if (!ev) return '';
    if (ev.event_id) return String(ev.event_id);
    return [ev.track_id || '', ev.timestamp || '', ev.type || ev.alert_type || ''].join('|');
  }

  function sourcePlace(source) {
    var s = String(source || '');
    if (!s) return '现场机位';
    if (s.indexOf('camera:0') !== -1) return 'AI 主相机位';
    if (s.indexOf('camera') !== -1) return s.replace('camera:', '相机 ');
    if (s.indexOf('.jpg') !== -1 || s.indexOf('demo') !== -1) return '离线演示源';
    return s.length > 18 ? s.slice(0, 18) + '…' : s;
  }

  function formatClockTime(ts) {
    if (!ts) return '--:--:--';
    var s = String(ts);
    if (/T\d{2}:\d{2}:\d{2}/.test(s)) return s.slice(s.indexOf('T') + 1, s.indexOf('T') + 9);
    var d = new Date(s);
    if (!isNaN(d.getTime())) return d.toTimeString().slice(0, 8);
    return s.slice(0, 19);
  }

  /* ================================================================ 舞台缩放 */

  function fitScreen() {
    var stage = $('screen-stage');
    if (!stage) return;
    var vw = window.innerWidth || document.documentElement.clientWidth || 1920;
    var vh = window.innerHeight || document.documentElement.clientHeight || 1080;
    var scale = Math.min(vw / 1920, vh / 1080);
    var ox = (vw - 1920 * scale) / 2;
    var oy = (vh - 1080 * scale) / 2;
    stage.style.transform = 'translate(' + ox.toFixed(2) + 'px, ' + oy.toFixed(2) + 'px) scale(' + scale.toFixed(5) + ')';
  }

  /* ================================================================ ECharts 管理 */

  var charts = {};
  var lastMockSig = '';
  var lastAlgoSig = '';
  var currentView = 'overview';
  var algoModelTab = 'PPE';
  var topicChart = null;

  var PALETTE = ['#38BDF8', '#34D399', '#FBBF24', '#818CF8', '#F472B6', '#2DD4BF'];
  var BASE_AXIS = {
    axisLine: { lineStyle: { color: '#2B597B' } },
    axisLabel: { color: '#8AA8C2', fontSize: 10 },
    splitLine: { lineStyle: { color: 'rgba(43, 89, 123, 0.25)' } }
  };

  function getChart(id) {
    var dom = $(id);
    if (!dom || !window.echarts) return null;
    if (!charts[id]) charts[id] = window.echarts.init(dom, null, { renderer: 'canvas' });
    return charts[id];
  }

  function disposeChart(id) {
    if (charts[id]) {
      try { charts[id].dispose(); } catch (e) { /* ignore */ }
      delete charts[id];
    }
  }

  function resizeVisibleCharts() {
    Object.keys(charts).forEach(function (id) {
      var dom = $(id);
      if (dom && dom.offsetParent !== null && charts[id] && !charts[id].isDisposed()) {
        try { charts[id].resize(); } catch (e) { /* ignore */ }
      }
    });
  }

  function baseGrid(left, right, top, bottom) {
    return { left: left || 36, right: right || 16, top: top || 30, bottom: bottom || 22, containLabel: false };
  }

  /* ================================================================ 视图路由 */

  function switchView(name) {
    if (name === 'algorithm') { openAlgoDialog(); return; }
    if (name !== 'overview') closeVideoMaximize();
    currentView = name;
    var tabs = document.querySelectorAll('.nav-tab');
    for (var i = 0; i < tabs.length; i++) tabs[i].classList.toggle('active', tabs[i].dataset.view === name);
    var views = document.querySelectorAll('.view');
    for (var j = 0; j < views.length; j++) views[j].classList.toggle('active', views[j].id === 'view-' + name);
    setTimeout(function () {
      resizeVisibleCharts();
      if (name === 'overview') {
        renderMockCharts(true);
      }
    }, 30);
  }

  function initRouting() {
    var tabs = document.querySelectorAll('.nav-tab');
    for (var i = 0; i < tabs.length; i++) {
      tabs[i].addEventListener('click', function () { switchView(this.dataset.view); });
    }
    var gotoBtns = document.querySelectorAll('[data-goto-view]');
    for (var j = 0; j < gotoBtns.length; j++) {
      gotoBtns[j].addEventListener('click', function () {
        var target = this.dataset.gotoView;
        if (target === 'algorithm') openAlgoDialog();
        else switchView(target);
      });
    }
    var fsBtn = $('screen-fullscreen');
    if (fsBtn) {
      fsBtn.addEventListener('click', function () {
        var docEl = document.documentElement;
        if (!document.fullscreenElement) {
          if (docEl.requestFullscreen) docEl.requestFullscreen().catch(function () { showToast('浏览器拦截了全屏请求，请按 F11', 'info', '全屏提示'); });
        } else if (document.exitFullscreen) {
          document.exitFullscreen();
        }
      });
    }
  }

  /* ================================================================ 视频播放（预加载换图，防闪烁） */

  function createFramePlayer(ids) {
    var box = $(ids.box), frame = $(ids.frame), badge = $(ids.badge), placeholder = $(ids.placeholder);
    var currentSrc = '', desiredSrc = '', seq = 0;

    return {
      update: function (url, badgeText, warn) {
        if (!box || !frame) return;
        if (badge) {
          if (badgeText) {
            badge.hidden = false;
            badge.classList.toggle('warn', !!warn);
            setText(badge, badgeText);
          } else {
            badge.hidden = true;
          }
        }
        if (!url) {
          desiredSrc = '';
          seq += 1;
          if (!currentSrc && placeholder) {
            placeholder.hidden = false;
            setText(placeholder, '无信号 · 等待实时推理画面');
          }
          return;
        }
        if (url === currentSrc) {
          frame.hidden = false;
          if (placeholder) placeholder.hidden = true;
          return;
        }
        if (url === desiredSrc) return;
        desiredSrc = url;
        var mySeq = ++seq;
        var loader = new Image();
        loader.onload = function () {
          if (mySeq !== seq || desiredSrc !== url) return;
          currentSrc = url;
          frame.src = url;
          frame.hidden = false;
          if (placeholder) placeholder.hidden = true;
        };
        loader.onerror = function () {
          if (mySeq !== seq) return;
          if (desiredSrc === url) desiredSrc = '';
        };
        loader.src = url;
      }
    };
  }

  var monitorPlayer = createFramePlayer({ box: 'video-box', frame: 'latest-frame', badge: 'video-badge', placeholder: 'mon-video-placeholder' });
  var ovLivePlayer = createFramePlayer({ box: 'ov-video-box', frame: 'ov-latest-frame', badge: 'ov-video-badge', placeholder: 'ov-video-placeholder' });

  function computeLiveVideo(data) {
    var live = (data && data.live) || {};
    var src = live.latest_image_url || '';
    var label = live.signal_label || live.signal || '';
    var warn = false;
    if (!src && !live.has_state && Array.isArray(data.images) && data.images.length) {
      var offline = data.images.filter(function (u) { return typeof u === 'string' && u.indexOf('latest.jpg') === -1; });
      if (offline.length) src = offline[Math.floor(Date.now() / 3000) % offline.length];
    }
    if (live.latest_image_url && live.image_stale) {
      warn = true;
      label = (label || '实时画面') + ' · 画面已过期';
    }
    return { src: src, label: label || '连接中', warn: warn, liveSource: live.source || '' };
  }

  /* ================================================================ 沙盘点位与视频联动 */

  // 默认 null：综合默认视角（实时推理 + 全量告警）
  var activePin = null;        // { id, type, real, label, mockImg }
  var alertFilterSource = null; // 非 null 时按 source 过滤首页告警流

  function getDefaultLiveSource() {
    if (lastStatusData && lastStatusData.live && lastStatusData.live.source) return lastStatusData.live.source;
    return 'camera:0';
  }

  function resetOverviewCameraPin() {
    activePin = null;
    alertFilterSource = null;
    updatePinActiveStyles();
    applyOverviewVideoMode();
    renderOverviewAlerts();
  }

  function updatePinActiveStyles() {
    var pins = document.querySelectorAll('.sandbox-pin');
    for (var i = 0; i < pins.length; i++) {
      var p = pins[i];
      var isActive = activePin && p.dataset.pinId === activePin.id;
      p.classList.toggle('active', !!isActive);
    }
  }

  function applyOverviewVideoMode() {
    var mockFrame = $('ov-mock-frame');
    var liveFrame = $('ov-latest-frame');
    var placeholder = $('ov-video-placeholder');
    var pending = $('ov-video-pending');
    var mockTag = $('ov-mock-tag');
    var srcTag = $('ov-video-src-tag');
    var pure = !D.isDemoMode() || D.getPureMode();
    var resetBtn = $('ov-filter-reset');

    if (!activePin || (activePin.type === 'camera' && activePin.real)) {
      if (mockFrame) { mockFrame.hidden = true; mockFrame.removeAttribute('src'); }
      if (pending) pending.hidden = true;
      if (mockTag) mockTag.hidden = true;
      if (srcTag) { srcTag.hidden = false; srcTag.className = 'src-badge src-real'; setText(srcTag, '真实接口'); }
      setText('ov-video-title', activePin ? ('实时 AI 检测 · ' + activePin.label) : '实时 AI 检测画面');
      if (resetBtn) {
        resetBtn.hidden = !alertFilterSource && !activePin;
        setText(resetBtn, '全部点位');
      }
      if (lastStatusData) {
        var lv = computeLiveVideo(lastStatusData);
        ovLivePlayer.update(lv.src, lv.label, lv.warn);
      } else if (liveFrame) {
        liveFrame.hidden = true;
        if (placeholder) placeholder.hidden = false;
      }
      return;
    }

    // 模拟机位
    if (liveFrame) liveFrame.hidden = true;
    if (pure) {
      if (mockFrame) mockFrame.hidden = true;
      if (placeholder) placeholder.hidden = true;
      if (pending) pending.hidden = false;
      if (mockTag) mockTag.hidden = true;
      if (srcTag) srcTag.hidden = true;
      setText('ov-video-title', activePin.label + ' · 数据接入中');
    } else {
      if (pending) pending.hidden = true;
      if (mockFrame && mockFrame.getAttribute('src') !== activePin.mockImg) mockFrame.src = activePin.mockImg;
      if (mockFrame) mockFrame.hidden = false;
      if (placeholder) placeholder.hidden = true;
      if (mockTag) mockTag.hidden = false;
      if (srcTag) srcTag.hidden = true;
      setText('ov-video-title', '模拟机位画面 · ' + activePin.label);
      setText('ov-video-badge', '离线演示贴图');
      var ob = $('ov-video-badge');
      if (ob) ob.classList.remove('warn');
    }
    if (resetBtn) { resetBtn.hidden = false; setText(resetBtn, '返回实时机位'); }
  }

  function onPinClick(btn) {
    var type = btn.dataset.type || 'camera';
    if (type === 'crane') { openTopicModal('machine'); return; }
    if (type === 'env') { openTopicModal('env'); return; }
    if (type === 'danger') { openTopicModal('risk'); return; }

    var real = btn.dataset.real === 'true';
    var id = btn.dataset.pinId;
    if (activePin && activePin.id === id) {
      resetOverviewCameraPin();
      return;
    }
    activePin = {
      id: id,
      type: 'camera',
      real: real,
      label: btn.dataset.label || '点位机位',
      mockImg: btn.dataset.mockImg || ''
    };
    // 真实机位按 source 过滤告警；模拟机位保持真实告警流全量展示
    alertFilterSource = real ? getDefaultLiveSource() : null;
    updatePinActiveStyles();
    applyOverviewVideoMode();
    renderOverviewAlerts();
  }

  function initSandbox() {
    var pins = document.querySelectorAll('.sandbox-pin');
    for (var i = 0; i < pins.length; i++) {
      pins[i].addEventListener('click', function () { onPinClick(this); });
    }
    var resetBtn = $('ov-filter-reset');
    if (resetBtn) resetBtn.addEventListener('click', resetOverviewCameraPin);
  }

  function toggleVideoMaximize(panelId, btnId) {
    var panel = $(panelId);
    var btn = $(btnId);
    if (!panel) return;
    var on = !panel.classList.contains('video-maximized');
    panel.classList.toggle('video-maximized', on);
    if (btn) setText(btn, on ? '还原' : '放大');
    setTimeout(function () { resizeVisibleCharts(); }, 50);
  }

  function closeVideoMaximize() {
    ['ov-video-panel', 'mon-video-panel'].forEach(function (pid) {
      var p = $(pid);
      if (p) p.classList.remove('video-maximized');
    });
    setText('ov-video-zoom', '放大');
    setText('mon-video-zoom', '放大');
  }

  /* ================================================================ 告警列表增量渲染（保滚动） */

  var CLOSURE_TEXT = { unprocessed: '未处理', processing: '处理中', closed: '已闭环' };

  function buildAlertCard(ev) {
    var key = eventKey(ev);
    var level = alertLevel(ev);
    var card = makeEl('div', 'alert-card');
    card.dataset.key = key;
    card._alertItem = ev;
    card.dataset.level = level;
    if (ev && ev.event_id) card.dataset.eventId = String(ev.event_id);

    var confTitle = '置信度 ' + fmtConf(ev.conf) + (ev.frame != null ? ' · 帧 ' + ev.frame : '') + ' · 点击查看证据与处置';
    card.title = confTitle;

    var thumbUrl = (typeof ev.snapshot_url === 'string' && /^\/evidence\/[0-9a-f]{32}\.jpg$/.test(ev.snapshot_url)) ? ev.snapshot_url : '';
    if (thumbUrl) {
      var img = makeEl('img', 'alert-thumb');
      img.loading = 'lazy';
      img.alt = '告警抓拍';
      img.src = thumbUrl;
      img.onerror = function () {
        if (img.parentNode) {
          var fb = makeEl('div', 'alert-thumb-fallback', '无图');
          img.parentNode.replaceChild(fb, img);
        }
      };
      card.appendChild(img);
    } else {
      card.appendChild(makeEl('div', 'alert-thumb-fallback', '实时'));
    }

    var main = makeEl('div', 'alert-main');
    var l1 = makeEl('div', 'alert-line1');
    var titleWrap = makeEl('div', 'alert-title-wrap');
    titleWrap.appendChild(makeEl('span', 'alert-type', alertLabel(ev)));
    titleWrap.appendChild(makeEl('span', 'level-tag ' + level, level === 'danger' ? '一级' : '二级'));
    l1.appendChild(titleWrap);

    var st = ev.event_id ? D.getClosureRecord(ev).status : 'unprocessed';
    var pill = makeEl('span', 'closure-pill ' + st, CLOSURE_TEXT[st]);
    pill.dataset.role = 'closure-pill';
    l1.appendChild(pill);
    main.appendChild(l1);

    var l2 = makeEl('div', 'alert-line2');
    l2.appendChild(makeEl('b', null, sourcePlace(ev.source)));
    l2.appendChild(document.createTextNode('  ·  ' + formatClockTime(ev.timestamp)));
    main.appendChild(l2);

    card.appendChild(main);
    card.addEventListener('click', function (ev2) {
      if (ev2 && ev2.stopPropagation) ev2.stopPropagation();
      openAlertDetail(ev);
    });
    return card;
  }

  function updateCardClosurePill(card, ref) {
    if (!card) return;
    var pill = card.querySelector('[data-role="closure-pill"]');
    if (!pill) return;
    var st = D.getClosureRecord(ref).status;
    var nextCls = 'closure-pill ' + st;
    if (pill.className !== nextCls) pill.className = nextCls;
    setText(pill, CLOSURE_TEXT[st]);
  }

  function createIncrementalList(containerId, pillId) {
    var container = $(containerId);
    var pill = $(pillId);
    var nodeMap = Object.create(null);
    var buffer = []; // 用户向下阅读期间缓存的新告警，不打扰当前阅读位置

    var listCache = [];

    function reconcileTop(list) {
      var rawSlice = (list || []).slice(0, 40);
      var nextKeys = [];
      var itemsByKey = Object.create(null);
      var seenInSlice = Object.create(null);
      rawSlice.forEach(function (ev) {
        var k = eventKey(ev);
        if (!k || seenInSlice[k]) return;
        seenInSlice[k] = true;
        nextKeys.push(k);
        itemsByKey[k] = ev;
      });

      // 仅移除掉出列表的旧节点或空占位，已有节点保留原 DOM 引用
      var toRemove = [];
      for (var i = 0; i < container.children.length; i++) {
        var ch = container.children[i];
        var dk = ch.dataset && ch.dataset.key;
        if (!dk || !seenInSlice[dk]) toRemove.push(ch);
      }
      toRemove.forEach(function (n) { if (n.parentNode === container) container.removeChild(n); });
      Object.keys(nodeMap).forEach(function (k) { if (!seenInSlice[k]) delete nodeMap[k]; });

      if (!nextKeys.length) {
        var emptyText = (container.id === 'ov-alerts' && alertFilterSource) ? '该过滤条件下暂无实时告警' : '暂无告警';
        container.appendChild(makeEl('div', 'alert-empty', emptyText));
        return;
      }

      // 按正确顺序补齐或移动位置变化的节点；同序节点完全不触碰 DOM
      for (var idx = 0; idx < nextKeys.length; idx++) {
        var key = nextKeys[idx];
        var node = nodeMap[key];
        if (!node) {
          node = buildAlertCard(itemsByKey[key]);
          nodeMap[key] = node;
        } else {
          node._alertItem = itemsByKey[key];
          updateCardClosurePill(node, itemsByKey[key]);
        }
        var currentAtIdx = container.children[idx] || null;
        if (currentAtIdx !== node) container.insertBefore(node, currentAtIdx);
      }
    }

    function flushBuffer(toTop) {
      if (!container) return;
      buffer = [];
      if (toTop) {
        reconcileTop(listCache);
        container.scrollTop = 0;
      } else {
        var oldH = container.scrollHeight, oldTop = container.scrollTop;
        reconcileTop(listCache);
        container.scrollTop = oldTop + Math.max(0, container.scrollHeight - oldH);
      }
      if (pill) pill.hidden = true;
    }

    function render(list, forceRebuild) {
      listCache = list || [];
      if (!container) return;

      // 始终原位同步现有节点的闭环胶囊（不改变几何尺寸）
      Object.keys(nodeMap).forEach(function (k) {
        updateCardClosurePill(nodeMap[k], nodeMap[k]._alertItem || nodeMap[k].dataset.eventId);
      });

      if (forceRebuild || container.scrollTop <= 30) {
        buffer = [];
        reconcileTop(listCache);
        if (pill) pill.hidden = true;
        return;
      }

      // 用户向下滚动阅读中：保持所有现有节点位置与顺序完全不动，新告警进入缓冲并显示角标
      listCache.slice(0, 40).forEach(function (ev) {
        var k = eventKey(ev);
        if (nodeMap[k]) return;
        if (buffer.some(function (b) { return eventKey(b) === k; })) return;
        buffer.push(ev);
      });
      if (pill && buffer.length > 0) {
        pill.hidden = false;
        setText(pill, '↑ 有 ' + buffer.length + ' 条新告警，点击刷新');
      } else if (pill) {
        pill.hidden = true;
      }
    }

    if (container) {
      container.addEventListener('scroll', function () {
        if (container.scrollTop <= 5 && buffer.length > 0) flushBuffer(false);
      });
    }

    if (pill) pill.addEventListener('click', function () { flushBuffer(true); });
    return { render: render, syncClosure: function () { Object.keys(nodeMap).forEach(function (k) { updateCardClosurePill(nodeMap[k], nodeMap[k]._alertItem || nodeMap[k].dataset.eventId); }); } };
  }

  var ovAlertList, monAlertList;

  function getRawAlerts(data) {
    var list = (data && Array.isArray(data.alerts)) ? data.alerts : [];
    return list.filter(function (a) {
      return a && String(a.status || '').toUpperCase() !== 'PENDING';
    }).slice().reverse(); // 最新在前
  }

  function renderOverviewAlerts() {
    if (!ovAlertList) return;
    var raw = getRawAlerts(lastStatusData);
    if (alertFilterSource) {
      raw = raw.filter(function (ev) { return String(ev.source || '') === String(alertFilterSource); });
    }
    ovAlertList.render(raw, false);
  }

  function renderMonitorAlerts() {
    if (!monAlertList) return;
    monAlertList.render(getRawAlerts(lastStatusData), false);
  }

  /* ================================================================ 今日告警统计与闭环 */

  var todayState = { total: 0, summary: { total: 0, unprocessed: 0, processing: 0, closed: 0, rateText: '--' }, range: D.getTodayRange() };

  function applyTodaySummaryToUI() {
    var s = todayState.summary;
    setText('kpi-today-count', isFinite(todayState.total) ? todayState.total : '--');
    var runTotal = lastStatusData ? (lastStatusData.total_alerts || 0) : 0;
    var suppressed = lastStatusData ? (lastStatusData.suppressed_alerts || 0) : 0;
    setText('kpi-today-sub', '本次运行累计 ' + runTotal + ' 起（重启清零）· 冷却抑制 ' + suppressed);
    setText('kpi-closure-rate', s.rateText);
    setText('kpi-closure-sub', s.total > 0
      ? ('未处理 ' + s.unprocessed + ' · 处理中 ' + s.processing + ' · 已闭环 ' + s.closed)
      : '今日暂无告警 · 已接入真实事件库');
    setText('ov-c-unprocessed', s.unprocessed);
    setText('ov-c-processing', s.processing);
    setText('ov-c-closed', s.closed);
  }

  function refreshClosureViews() {
    if (ovAlertList) ovAlertList.syncClosure();
    if (monAlertList) monAlertList.syncClosure();
    if (historyState.items.length) syncHistoryClosureCells();
  }

  var todayReq = 0;
  var todayBusy = false;
  function refreshTodayAlerts(force) {
    if (document.hidden && !force) return Promise.resolve();
    if ((todayBusy && !force) || !D) return Promise.resolve();
    var req = ++todayReq;
    todayBusy = true;
    return D.fetchTodaySummary().then(function (res) {
      if (req !== todayReq) return;
      todayState.total = res.summary.total;
      todayState.range = res.range;
      todayState.summary = res.summary;
      applyTodaySummaryToUI();
      refreshClosureViews();
    }).catch(function () {
      // 接口暂不可用时保留上次有效统计。
    }).then(function () {
      if (req === todayReq) todayBusy = false;
    });
  }

  /* ================================================================ 告警详情与闭环编辑 */

  var detailItem = null;
  var detailEdit = { status: 'unprocessed' };

  function openDialog(el) {
    if (!el) return;
    if (typeof el.showModal === 'function') {
      if (!el.open) {
        try { el.showModal(); } catch (e) { el.setAttribute('open', ''); }
      }
    } else el.setAttribute('open', '');
  }

  function closeDialog(el) {
    if (!el) return;
    if (typeof el.close === 'function' && el.open) {
      try { el.close(); return; } catch (e) { /* fallback */ }
    }
    el.removeAttribute('open');
  }

  function openAlertDetail(item) {
    detailItem = item || {};
    var rec = D.getClosureRecord(String(detailItem.event_id || ''));
    detailEdit.status = rec.status;

    setText('ad-title', alertLabel(detailItem) + ' · 详情与处置');
    var meta = $('ad-meta');
    clearEl(meta);
    var rows = [
      ['告警类型', alertLabel(detailItem)],
      ['告警等级', alertLevel(detailItem) === 'danger' ? '一级' : '二级'],
      ['识别类别', detailItem.class || '-'],
      ['置信度', fmtConf(detailItem.conf)],
      ['发生时间', detailItem.timestamp || '-'],
      ['来源位置', sourcePlace(detailItem.source) + '（' + (detailItem.source || '-') + '）'],
      ['目标编号', detailItem.track_id != null ? String(detailItem.track_id) : '-'],
      ['记录编号', detailItem.event_id ? String(detailItem.event_id) : '（未入库实时事件）'],
      ['检测状态', detailItem.status || '-']
    ];
    rows.forEach(function (r) {
      var line = makeEl('div', 'history-detail-row');
      line.textContent = r[0] + '：' + r[1];
      meta.appendChild(line);
    });

    var img = $('ad-evidence');
    var empty = $('ad-evidence-empty');
    var url = (typeof detailItem.snapshot_url === 'string' && /^\/evidence\/[0-9a-f]{32}\.jpg$/.test(detailItem.snapshot_url)) ? detailItem.snapshot_url : '';
    var legend = $('ad-evidence-legend');
    if (url) {
      img.onerror = function () { img.hidden = true; empty.hidden = false; empty.textContent = '证据图加载失败'; if (legend) legend.hidden = true; };
      img.src = url;
      img.hidden = false;
      empty.hidden = true;
      if (legend) legend.hidden = false;
    } else {
      img.removeAttribute('src');
      img.hidden = true;
      empty.hidden = false;
      empty.textContent = detailItem.event_id ? '该告警暂无证据截图' : '实时帧事件尚未生成独立证据图（入库后可在此查看）';
      if (legend) legend.hidden = true;
    }

    var canSave = !!detailItem.event_id;
    $('ad-operator').value = rec.operator || '';
    $('ad-note').value = rec.note || '';
    syncDetailSeg();
    setText('ad-saved-hint', canSave ? (rec.updatedAt ? '上次保存：' + formatClockTime(rec.updatedAt) : '保存至告警数据库，刷新后保持') : '该条为未入库实时帧事件，暂无法保存处置状态');
    openDialog($('alert-detail-dialog'));
  }

  function syncDetailSeg() {
    var btns = $('ad-status-seg') ? $('ad-status-seg').querySelectorAll('.seg-btn') : [];
    for (var i = 0; i < btns.length; i++) {
      btns[i].classList.toggle('active', btns[i].dataset.closureStatus === detailEdit.status);
    }
  }

  function saveDetailClosure() {
    if (!detailItem || !detailItem.event_id) {
      showToast('该告警暂未入库生成记录编号，无法绑定处置状态', 'warning', '提示');
      return;
    }
    var operator = ($('ad-operator').value || '').trim() || '值班安全员';
    var note = $('ad-note').value || '';
    var saveBtn = $('ad-save');
    if (saveBtn) saveBtn.disabled = true;
    var eventId = String(detailItem.event_id);
    var status = detailEdit.status;
    D.saveClosureRecord(eventId, { status: status, operator: operator, note: note }).then(function () {
      refreshClosureViews();
      refreshTodayAlerts(true);
      if ($("history-dialog").open && $("history-closure-filter").value) loadHistory();
      if (detailItem && String(detailItem.event_id) === eventId) {
        setText('ad-saved-hint', '已保存 ✓ ' + new Date().toTimeString().slice(0, 8));
      }
      showToast('闭环状态已更新为「' + CLOSURE_TEXT[status] + '」', 'success', '处置已保存');
    }).catch(function (err) {
      showToast('保存失败：' + err.message, 'warning', '处置未保存');
    }).then(function () {
      if (saveBtn) saveBtn.disabled = false;
    });
  }

  function initAlertDetail() {
    var closeBtn = $('ad-close');
    if (closeBtn) closeBtn.addEventListener('click', function () { closeDialog($('alert-detail-dialog')); });
    var segBtns = $('ad-status-seg') ? $('ad-status-seg').querySelectorAll('.seg-btn') : [];
    for (var i = 0; i < segBtns.length; i++) {
      segBtns[i].addEventListener('click', function () {
        detailEdit.status = this.dataset.closureStatus;
        syncDetailSeg();
      });
    }
    var saveBtn = $('ad-save');
    if (saveBtn) saveBtn.addEventListener('click', saveDetailClosure);

  }

  /* ================================================================ Toast（CSS 类控制样式） */

  var toastTimer = null;

  function hideToast() {
    var toast = $('toast');
    if (toast) toast.hidden = true;
    if (toastTimer) { clearTimeout(toastTimer); toastTimer = null; }
  }

  function showToast(message, level, title) {
    var toast = $('toast');
    if (!toast) return;
    toast.className = 'toast level-' + (level || 'danger');
    setText('toast-title', title || (level === 'danger' ? '安全告警' : '提示'));
    setText('toast-text', message == null ? '' : String(message));
    toast.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(hideToast, 4200);
  }

  function initToast() {
    var closeBtn = $('toast-close');
    if (closeBtn) closeBtn.addEventListener('click', function (ev) { if (ev && ev.preventDefault) ev.preventDefault(); hideToast(); });
  }

  /* ================================================================ 状态轮询与实时渲染 */

  var lastStatusData = null;
  var lastStatusError = '';
  var seenAlertKeys = Object.create(null);
  var seenInitDone = false;

  function updateSignal(live) {
    var sig = $('signal');
    if (!sig) return;
    var code = (live && live.signal) || 'offline';
    sig.className = 'signal ' + code;
    setText(sig, (live && live.signal_label) || code || '未知');
  }

  function getCurrentPersonCount(live) {
    var counts = live && live.current_counts;
    if (counts && typeof counts === 'object' && Object.prototype.hasOwnProperty.call(counts, 'Person')) return counts.Person;
    if (live && live.person_count != null) return live.person_count;
    return null;
  }

  // 现场统计行：按键原位更新文本，不清空容器、不抢滚动
  function renderKeyedStatRows(containerId, rows) {
    var container = $(containerId);
    if (!container) return;
    var existing = container._rowMap || (container._rowMap = Object.create(null));
    var keep = Object.create(null);
    rows.forEach(function (r) {
      var key = r[0], label = r[1], val = r[2];
      keep[key] = true;
      var row = existing[key];
      if (!row) {
        row = makeEl('div', 'stat-row');
        row.appendChild(makeEl('span', null, label));
        row.appendChild(makeEl('span', null, val));
        container.appendChild(row);
        existing[key] = row;
      } else {
        setText(row.children[0], label);
        setText(row.children[1], val);
      }
    });
    Object.keys(existing).forEach(function (k) {
      if (!keep[k] && existing[k].parentNode === container) {
        container.removeChild(existing[k]);
        delete existing[k];
      }
    });
  }

  function renderClassStatsInPlace(counts) {
    var entries = Object.keys(counts || {}).map(function (k) { return [k, k, counts[k]]; });
    renderKeyedStatRows('stats', entries);
  }

  function processNewEventToasts(data) {
    var list = getRawAlerts(data);
    list.forEach(function (ev) {
      var k = eventKey(ev);
      if (!k) return;
      if (!Object.prototype.hasOwnProperty.call(seenAlertKeys, k)) {
        seenAlertKeys[k] = true;
        if (seenInitDone && alertLevel(ev) === 'danger') {
          showToast(sourcePlace(ev.source) + ' 检测到「' + alertLabel(ev) + '」，请及时到场核查', 'danger', '一级安全告警');
        }
      }
    });
    seenInitDone = true;
    var keys = Object.keys(seenAlertKeys);
    if (keys.length > 2000) {
      for (var i = 0; i < keys.length - 1500; i++) delete seenAlertKeys[keys[i]];
    }
  }

  function renderStatus(data) {
    lastStatusData = data;
    var live = data.live || {};
    D.rememberClosureRecords(data.alerts);
    D.rememberClosureRecords(live.alerts);
    var models = data.models || {};
    var ppe = models.PPE || {}, fire = models.FireSmoke || {};
    var ps = ppe.summary || {}, fs = fire.summary || {};

    // 模型卡片（验证最佳与独立测试分列标注）
    setText('ppe-map', fmtMap(ps.best_map50));
    setText('ppe-sub', '验证峰值第 ' + (ps.best_epoch || '-') + ' 轮 · P ' + pct(ps.best_precision) + ' · R ' + pct(ps.best_recall));
    setText('fire-map', fmtMap(fs.best_map50));
    setText('fire-sub', '验证峰值第 ' + (fs.best_epoch || '-') + ' 轮 · P ' + pct(fs.best_precision) + ' · R ' + pct(fs.best_recall));
    setText('algo-ppe-val', fmtMap(ps.best_map50));
    setText('algo-ppe-val-sub', '峰值第 ' + (ps.best_epoch || '-') + ' 轮 · 共记录 ' + (ps.epochs_recorded || 0) + ' 轮');
    setText('algo-fire-val', fmtMap(fs.best_map50));
    setText('algo-fire-val-sub', '峰值第 ' + (fs.best_epoch || '-') + ' 轮 · 共记录 ' + (fs.epochs_recorded || 0) + ' 轮');

    // 首页算法状态卡：主值统一使用独立测试集口径，验证集最佳单独标注
    setText('ov-ppe-map', '0.7018');
    setText('ov-fire-map', '0.6602');
    setText('ov-val-map-note', fmtMap3(ps.best_map50) + '/' + fmtMap3(fs.best_map50));

    updateSignal(live);
    var lv = computeLiveVideo(data);
    monitorPlayer.update(lv.src, lv.label, lv.warn);
    // 首页若当前为真实推理视角则同步画面
    if (!activePin || (activePin.type === 'camera' && activePin.real)) {
      ovLivePlayer.update(lv.src, lv.label, lv.warn);
    }

    var cp = getCurrentPersonCount(live);
    setText('current-people', cp != null ? cp : '--');
    setText('ov-current-people', cp != null ? cp : '--');
    setText('ov-frame-count', data.frame_count != null ? data.frame_count : '--');
    setText('ov-suppressed', data.suppressed_alerts != null ? data.suppressed_alerts : '--');

    renderKeyedStatRows('live-stats', [
      ['run', '本次运行累计', data.total_alerts != null ? data.total_alerts + ' 起' : (live.total_alerts || 0) + ' 起'],
      ['supp', '冷却去重抑制', String(data.suppressed_alerts != null ? data.suppressed_alerts : 0) + ' 次'],
      ['frame', '处理帧数', String(data.frame_count || 0)],
      ['det', '检测框总数', String(data.detection_count || 0)],
      ['src', '数据源', (live.mode || '-') + ' · ' + (live.source || '-')],
      ['status', '运行状态', live.error || live.reason || (live.signal_label || '--')]
    ]);
    renderClassStatsInPlace(data.class_counts || {});
    setText('meta', '帧数 ' + (data.frame_count || 0) + ' · 检测框 ' + (data.detection_count || 0) + ' · 本次累计告警 ' + (data.total_alerts || 0) + ' · 抑制 ' + (data.suppressed_alerts || 0));

    renderOverviewAlerts();
    renderMonitorAlerts();
    refreshClosureViews();
    processNewEventToasts(data);

    // 训练曲线仅在弹窗打开且轮数或末轮数值变化时重绘，不每秒无差别重画
    if (isAlgoDialogOpen()) renderAlgoCharts(false);
    applyTodaySummaryToUI();
  }

  var refreshBusy = false;
  function refreshStatus() {
    if (document.hidden) return Promise.resolve();
    if (refreshBusy) return Promise.resolve();
    refreshBusy = true;
    return D.fetchStatus().then(function (data) {
      if (!data || typeof data !== 'object') throw new Error('状态数据格式错误');
      lastStatusError = '';
      renderStatus(data);
    }).catch(function (err) {
      var sig = $('signal');
      if (sig) { sig.className = 'signal error'; setText(sig, '服务离线'); }
      setText('meta', '状态接口暂不可用：' + (err && err.message ? err.message : String(err)));
      var msg = (err && err.message) ? err.message : String(err);
      if (lastStatusError !== msg) {
        lastStatusError = msg;
        showToast('状态接口连接失败：' + msg, 'warning', '连接异常');
      }
    }).then(function () { refreshBusy = false; });
  }

  /* ================================================================ 模拟业务模块（ECharts + Mock JSON） */

  function getMockDataSync() { return window._lastMockData || null; }

  function renderLabor(labor) {
    setText('labor-summary', '今日出勤 ' + (labor.attendanceRate || '--') + '% · 关键岗位到岗 ' + (labor.keyPostRate || '--') + '%');
    var pie = getChart('labor-pie');
    if (pie) {
      pie.setOption({
        color: PALETTE,
        tooltip: { trigger: 'item', formatter: '{b}: {c} 人 ({d}%)' },
        legend: { orient: 'vertical', right: 0, top: 'center', itemWidth: 8, itemHeight: 8, itemGap: 5, textStyle: { color: '#9FC3DF', fontSize: 9 } },
        series: [{
          type: 'pie', radius: ['46%', '72%'], center: ['31%', '50%'],
          avoidLabelOverlap: true, label: { show: false }, labelLine: { show: false },
          data: (labor.trades || []).map(function (t) { return { name: t.name, value: t.count }; })
        }]
      });
    }
    var postsBox = $('labor-posts');
    if (postsBox) {
      var sig = JSON.stringify(labor.keyPosts || []);
      if (postsBox._sig !== sig) {
        postsBox._sig = sig;
        clearEl(postsBox);
        (labor.keyPosts || []).forEach(function (p) {
          var wrap = makeEl('div', 'kp-row');
          var top = makeEl('div', 'kp-row-top');
          top.appendChild(makeEl('span', null, p.name));
          top.appendChild(makeEl('span', null, p.on + '/' + p.total));
          wrap.appendChild(top);
          var track = makeEl('div', 'bar-track');
          var fill = makeEl('div', 'bar-fill' + (p.on < p.total ? ' warn' : ''));
          fill.style.width = Math.max(0, Math.min(100, Math.round((p.on / Math.max(1, p.total)) * 100))) + '%';
          track.appendChild(fill);
          wrap.appendChild(track);
          postsBox.appendChild(wrap);
        });
      }
    }
  }

  function gaugeOption(title, value, max, unit, color) {
    return {
      series: [{
        type: 'gauge', startAngle: 210, endAngle: -30, min: 0, max: max,
        radius: '94%', center: ['50%', '58%'],
        axisLine: { lineStyle: { width: 6, color: [[0.7, color], [1, '#1B3E5C']] } },
        pointer: { show: false }, axisTick: { show: false }, splitLine: { show: false }, axisLabel: { show: false },
        anchor: { show: false },
        title: { offsetCenter: [0, '42%'], color: '#8AA8C2', fontSize: 10 },
        detail: { valueAnimation: true, offsetCenter: [0, '2%'], color: '#E2F1FF', fontSize: 17, fontWeight: 'bold', formatter: '{value}' },
        data: [{ value: value, name: title + (unit ? ' ' + unit : '') }]
      }]
    };
  }

  function renderEnv(env) {
    var g1 = getChart('gauge-pm25'); if (g1) g1.setOption(gaugeOption('PM2.5', env.pm25, 150, '', env.pm25 > 75 ? '#FBBF24' : '#34D399'));
    var g2 = getChart('gauge-pm10'); if (g2) g2.setOption(gaugeOption('PM10', env.pm10, 200, '', env.pm10 > 120 ? '#FBBF24' : '#38BDF8'));
    var g3 = getChart('gauge-noise'); if (g3) g3.setOption(gaugeOption('噪声 dB', env.noiseDb, 100, '', env.noiseDb > 65 ? '#FBBF24' : '#38BDF8'));

    var trend = getChart('env-trend');
    if (trend) {
      trend.setOption({
        color: ['#38BDF8', '#34D399'],
        tooltip: { trigger: 'axis' },
        legend: { data: ['PM10', 'PM2.5'], top: 0, right: 0, itemWidth: 10, itemHeight: 8, textStyle: { color: '#8AA8C2', fontSize: 10 } },
        grid: baseGrid(28, 12, 24, 20),
        xAxis: Object.assign({ type: 'category', data: env.hours, boundaryGap: false }, BASE_AXIS),
        yAxis: Object.assign({ type: 'value' }, BASE_AXIS),
        series: [
          { name: 'PM10', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 2 }, data: env.pm10Trend, markLine: { silent: true, symbol: 'none', label: { color: '#FBBF24', fontSize: 9, formatter: '限值 {c}' }, lineStyle: { color: '#FBBF24', type: 'dashed' }, data: [{ yAxis: env.pm10Limit || 150 }] } },
          { name: 'PM2.5', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 1.6 }, data: env.pm25Trend }
        ]
      });
    }
    setText('env-spray', '喷淋联动：' + (env.sprayAuto ? '自动模式' : '手动模式') + ' · 当前' + (env.spraying ? '喷淋中' : '待机') + ' · 监测站 ' + env.stationsOnline + '/' + env.stationsTotal + ' 在线');
  }

  function renderMachine(data) {
    var box = $('crane-list');
    if (box) {
      var sig = JSON.stringify(data.cranes || []);
      if (box._sig !== sig) {
        box._sig = sig;
        clearEl(box);
        (data.cranes || []).forEach(function (c) {
          var item = makeEl('div', 'crane-item');
          var top = makeEl('div', 'crane-row-top');
          var left = makeEl('span', null, c.name + ' 力矩比 ' + c.momentRatio + '%');
          var right = makeEl('span', 'crane-pill ' + (c.status === 'warning' ? 'warning' : 'normal'), (c.status === 'warning' ? '预警 ' : '正常 ') + c.momentRatio + '%');
          top.appendChild(left); top.appendChild(right);
          item.appendChild(top);
          var track = makeEl('div', 'bar-track');
          var fill = makeEl('div', 'bar-fill' + (c.status === 'warning' ? ' crane-warn' : ''));
          fill.style.width = Math.min(100, c.momentRatio) + '%';
          track.appendChild(fill);
          item.appendChild(track);
          item.title = '额定载荷 ' + c.loadT + ' t · 风速 ' + c.windSpeed + ' m/s · 力矩预警阈值 85%';
          box.appendChild(item);
        });
      }
    }
    var elev = $('elevator-row');
    if (elev) {
      var esig = JSON.stringify(data.elevators || []);
      if (elev._sig !== esig) {
        elev._sig = esig;
        clearEl(elev);
        (data.elevators || []).forEach(function (e) {
          var chip = makeEl('div', 'elev-chip');
          chip.appendChild(makeEl('span', null, e.name));
          chip.appendChild(makeEl('span', null, '载重 ' + e.loadRatio + '% · ' + e.people + '人'));
          elev.appendChild(chip);
        });
      }
    }
  }

  function renderRisk(risk) {
    setText('risk-pit-val', risk.pitDispNow.toFixed(1) + ' mm');
    setText('risk-pit-sub', '报警值 ' + risk.pitDispLimit.toFixed(1) + ' · 速率 ' + risk.pitRate + ' mm/d');
    setText('risk-form-val', risk.formDispNow.toFixed(1) + ' mm');
    setText('risk-form-sub', '报警值 ' + risk.formDispLimit.toFixed(1) + ' · 传感器在线 ' + risk.sensorsOnline + '/' + risk.sensorsTotal);

    var chart = getChart('risk-chart');
    if (chart) {
      chart.setOption({
        color: ['#FBBF24', '#34D399'],
        tooltip: { trigger: 'axis' },
        legend: { data: ['基坑位移', '高支模沉降'], top: 0, right: 0, itemWidth: 10, itemHeight: 8, textStyle: { color: '#8AA8C2', fontSize: 10 } },
        grid: baseGrid(30, 12, 24, 20),
        xAxis: Object.assign({ type: 'category', data: risk.hours, boundaryGap: false }, BASE_AXIS),
        yAxis: Object.assign({ type: 'value', max: 24 }, BASE_AXIS),
        series: [
          { name: '基坑位移', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 2 }, data: risk.pitSeries, markLine: { silent: true, symbol: 'none', label: { color: '#F87171', fontSize: 9, formatter: '基坑阈值 {c}' }, lineStyle: { color: '#F87171', type: 'dashed' }, data: [{ yAxis: risk.pitDispLimit }] } },
          { name: '高支模沉降', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 2 }, data: risk.formSeries }
        ]
      });
    }
  }

  function renderProgress(pg) {
    var box = $('progress-bars');
    if (box) {
      var sig = JSON.stringify(pg.items || []);
      if (box._sig !== sig) {
        box._sig = sig;
        clearEl(box);
        (pg.items || []).forEach(function (it) {
          var row = makeEl('div', 'pg-row');
          var top = makeEl('div', 'pg-top');
          top.appendChild(makeEl('span', null, it.name));
          top.appendChild(makeEl('span', null, '实际 ' + it.actual + '% / 计划 ' + it.plan + '%'));
          row.appendChild(top);
          var track = makeEl('div', 'pg-track');
          var actual = makeEl('div', 'pg-actual');
          actual.style.width = Math.min(100, it.actual) + '%';
          var plan = makeEl('div', 'pg-plan');
          plan.style.left = Math.min(100, it.plan) + '%';
          track.appendChild(actual); track.appendChild(plan);
          row.appendChild(track);
          box.appendChild(row);
        });
      }
    }
    setText('progress-output', '本月产值 ' + pg.monthOutput + ' / ' + pg.monthTarget + ' 万元 · 计划完成率 ' + pg.outputRate + '%');
  }

  function renderMockCharts(force) {
    if (D.getPureMode() || currentView !== 'overview') return;
    var mockData = window._lastMockData;
    if (!mockData) return;
    var sig = JSON.stringify(mockData);
    if (!force && sig === lastMockSig) return;
    lastMockSig = sig;

    var kp = mockData.kpi || {};
    setText('kpi-labor-count', kp.onsiteWorkers != null ? kp.onsiteWorkers : '--');
    setText('kpi-labor-sub', '出勤率 ' + (kp.attendanceRate || '--') + '% · 在册 ' + (kp.attendanceTotal || '--') + ' 人');
    setText('kpi-env-main', mockData.environment ? mockData.environment.pm10 : '--');
    setText('kpi-env-sub', 'PM2.5 ' + (mockData.environment ? mockData.environment.pm25 : '--') + ' μg/m³ · 噪声 ' + (mockData.environment ? mockData.environment.noiseDb : '--') + ' dB · 达标');
    setText('kpi-device-count', (kp.devicesOnline != null ? kp.devicesOnline : '--') + '/' + (kp.devicesTotal != null ? kp.devicesTotal : '--'));
    setText('kpi-device-sub', '塔机 ' + (kp.craneOnline || '--') + ' 台 · 升降机 ' + (kp.elevatorOnline || '--') + ' 台在线');

    renderLabor(mockData.labor || {});
    renderEnv(mockData.environment || {});
    renderMachine(mockData);
    renderRisk(mockData.hazards || {});
    renderProgress(mockData.progress || {});
  }

  function refreshMockData(forceCharts) {
    if (!D || !D.isDemoMode()) return;
    if (document.hidden && !forceCharts) return;
    D.getMockViewData().then(function (res) {
      window._lastMockData = res.data;
      if (currentView === 'overview') renderMockCharts(!!forceCharts);
    }).catch(function () { /* Mock 文件缺失时保持占位 */ });
  }

  function applyPureMode() {
    var demo = D.isDemoMode();
    var pure = !demo || D.getPureMode();
    document.body.classList.toggle('pure-mode', pure);
    var btn = $('pure-toggle');
    if (btn) {
      btn.classList.toggle('pure-on', pure);
      btn.disabled = !demo;
      setText(btn, !demo ? '仅显示真实数据' : (pure ? '纯净验收模式' : '演示标识：开'));
    }
    var tags = document.querySelectorAll('.sandbox-pin .pin-tag.demo');
    for (var i = 0; i < tags.length; i++) setText(tags[i], pure ? '未接入' : '演示');

    applyOverviewVideoMode();
    if (!pure) {
      lastMockSig = '';
      refreshMockData(true);
    }
  }

  function initPureToggle() {
    var btn = $('pure-toggle');
    if (btn) btn.addEventListener('click', function () {
      if (!D.isDemoMode()) return;
      D.setPureMode(!D.getPureMode());
      applyPureMode();
      showToast(D.getPureMode() ? '已切换纯净验收模式：隐藏模拟数据与贴图，未接入项显示「数据接入中」' : '已切换演示模式：模拟业务模块展示演示数据角标', 'info', '模式切换');
    });
    applyPureMode();
  }

  /* ================================================================ 专题弹窗（业务占位详情 + 吊钩贴图） */

  function closeTopicModal() {
    if (topicChart) {
      try { topicChart.dispose(); } catch (e) { /* ignore */ }
      topicChart = null;
    }
    closeDialog($('topic-dialog'));
  }

  function addKpiTiles(box, items) {
    var grid = makeEl('div', 'topic-kpis');
    items.forEach(function (it) {
      var cell = makeEl('div', 'topic-kpi');
      cell.appendChild(makeEl('span', null, it[0]));
      cell.appendChild(makeEl('b', null, it[1]));
      grid.appendChild(cell);
    });
    box.appendChild(grid);
  }

  function openTopicModal(kind) {
    var body = $('topic-body');
    clearEl(body);
    var pure = !D.isDemoMode() || D.getPureMode();
    var titles = { labor: '劳务实名制管理', env: '环境监测与喷淋联动', machine: '起重机械安全监控', risk: '危大工程监测', progress: '形象进度与产值' };
    setText('topic-title', titles[kind] || '模块详情');
    setText('topic-sub', pure ? '纯净验收模式 · 未接入现场真实数据源' : '演示数据占位 · 后期替换为真实业务接口');
    openDialog($('topic-dialog'));

    if (pure) {
      var note = makeEl('div', 'topic-note', '数据接入中：当前模块未接入现场硬件或业务系统接口。在纯净验收模式下不展示模拟数字，接入真实接口并关闭对应 MOCK_FLAGS 后此处将自动切换为实测值。');
      body.appendChild(note);
      return;
    }
    var mockData = window._lastMockData;
    if (!mockData) {
      body.appendChild(makeEl('div', 'topic-note', '模拟数据加载中，请稍候重试。'));
      refreshMockData(true);
      return;
    }

    var chartDom = makeEl('div', 'topic-chart-box');
    setTimeout(function () {
      if (chartDom && chartDom.isConnected && window.echarts) {
        topicChart = window.echarts.init(chartDom);
        topicChart.resize();
      }
    }, 60);

    if (kind === 'labor') {
      var l = mockData.labor;
      addKpiTiles(body, [['在场人数', mockData.kpi.onsiteWorkers + ' 人'], ['到岗率', l.attendanceRate + '%'], ['关键岗位到岗', l.keyPostRate + '%'], ['工种数量', l.trades.length + ' 类']]);
      var tnote = makeEl('div', 'topic-note');
      tnote.textContent = '工种分布：' + l.trades.map(function (t) { return t.name + ' ' + t.count + ' 人'; }).join(' · ');
      body.appendChild(tnote);
    } else if (kind === 'env') {
      var e = mockData.environment;
      addKpiTiles(body, [['PM2.5', e.pm25 + ' μg/m³'], ['PM10', e.pm10 + ' μg/m³'], ['噪声', e.noiseDb + ' dB'], ['监测站在线', e.stationsOnline + '/' + e.stationsTotal]]);
      var enote = makeEl('div', 'topic-note', '喷淋联动规则（模拟）：PM10 超过 ' + e.pm10Limit + ' μg/m³ 自动启动喷淋降尘，回落至 100 μg/m³ 以下自动停止；接入真实扬尘设备后按设备返回值联动。');
      body.appendChild(enote);
    } else if (kind === 'machine') {
      var grid = makeEl('div', 'topic-grid-2');
      var leftBox = makeEl('div');
      leftBox.style.cssText = 'display:flex;flex-direction:column;min-height:0;gap:8px;';
      var hookImg = makeEl('img', 'topic-img');
      hookImg.src = '/dashboard/assets/mock/crane-hook.webp';
      hookImg.alt = '吊钩可视化示意贴图';
      hookImg.style.cssText = 'flex:1;min-height:0;';
      leftBox.appendChild(hookImg);
      leftBox.appendChild(makeEl('div', 'topic-note', '左图为项目工地样本压缩贴图，演示「吊钩可视化」机位占位效果；接入塔机视频流后替换为实时吊钩画面。'));
      grid.appendChild(leftBox);
      var rightBox = makeEl('div');
      rightBox.style.cssText = 'display:flex;flex-direction:column;min-height:0;gap:10px;';
      var cbox = chartDom.cloneNode(true);
      rightBox.appendChild(cbox);
      var elevNote = makeEl('div', 'topic-note');
      elevNote.textContent = '施工升降机：' + (mockData.elevators || []).map(function (s) { return s.name + ' 载重 ' + s.loadRatio + '%（' + s.people + ' 人）'; }).join('；');
      rightBox.appendChild(elevNote);
      grid.appendChild(rightBox);
      body.appendChild(grid);
      setTimeout(function () {
        if (window.echarts && cbox.isConnected) {
          topicChart = window.echarts.init(cbox);
          topicChart.setOption({
            title: { text: '塔机实时力矩比（%）', textStyle: { color: '#E2F1FF', fontSize: 13 } },
            tooltip: { trigger: 'axis' },
            grid: baseGrid(40, 24, 44, 30),
            xAxis: Object.assign({ type: 'category', data: mockData.cranes.map(function (c) { return c.name; }) }, BASE_AXIS),
            yAxis: Object.assign({ type: 'value', max: 100 }, BASE_AXIS),
            series: [{
              type: 'bar', barWidth: 42, data: mockData.cranes.map(function (c) { return c.momentRatio; }),
              itemStyle: { color: function (p) { return p.value >= 85 ? '#FBBF24' : '#38BDF8'; } },
              markLine: { symbol: 'none', label: { formatter: '预警阈值 85%', color: '#F87171' }, lineStyle: { color: '#F87171', type: 'dashed' }, data: [{ yAxis: 85 }] }
            }]
          });
        }
      }, 80);
      return;
    } else if (kind === 'risk') {
      var r = mockData.hazards;
      addKpiTiles(body, [['基坑当前位移', r.pitDispNow + ' mm'], ['基坑报警阈值', r.pitDispLimit + ' mm'], ['高支模沉降', r.formDispNow + ' mm'], ['传感器在线', r.sensorsOnline + '/' + r.sensorsTotal]]);
      body.appendChild(makeEl('div', 'topic-note', '危大工程预警分级（示意）：监测值达到报警阈值 70% 进入关注区，达到 100% 触发红色报警并通知安全总监与监理。'));
    } else if (kind === 'progress') {
      var p = mockData.progress;
      addKpiTiles(body, [['本月计划产值', p.monthTarget + ' 万'], ['本月实际产值', p.monthOutput + ' 万'], ['产值完成率', p.outputRate + '%'], ['分项工程', p.items.length + ' 项']]);
      body.appendChild(makeEl('div', 'topic-note', '进度对比：' + p.items.map(function (it) { return it.name + ' 计划 ' + it.plan + '% / 实际 ' + it.actual + '%'; }).join('；')));
    }

    body.appendChild(chartDom);
    if (chartDom.isConnected && window.echarts) {
      setTimeout(function () {
        if (!chartDom.isConnected) return;
        if (!topicChart) topicChart = window.echarts.init(chartDom);
        if (kind === 'env') {
          topicChart.setOption({
            color: ['#38BDF8', '#34D399'], tooltip: { trigger: 'axis' }, legend: { textStyle: { color: '#8AA8C2' } },
            grid: baseGrid(40, 24, 40, 30),
            xAxis: Object.assign({ type: 'category', data: mockData.environment.hours }, BASE_AXIS),
            yAxis: Object.assign({ type: 'value' }, BASE_AXIS),
            series: [
              { name: 'PM10', type: 'line', smooth: true, data: mockData.environment.pm10Trend, markLine: { symbol: 'none', data: [{ yAxis: mockData.environment.pm10Limit, name: 'PM10限值' }], label: { color: '#FBBF24' }, lineStyle: { color: '#FBBF24', type: 'dashed' } } },
              { name: 'PM2.5', type: 'line', smooth: true, data: mockData.environment.pm25Trend }
            ]
          });
        } else if (kind === 'risk') {
          topicChart.setOption({
            color: ['#FBBF24', '#34D399'], tooltip: { trigger: 'axis' }, legend: { textStyle: { color: '#8AA8C2' } },
            grid: baseGrid(40, 24, 40, 30),
            xAxis: Object.assign({ type: 'category', data: mockData.hazards.hours }, BASE_AXIS),
            yAxis: Object.assign({ type: 'value', max: 24 }, BASE_AXIS),
            series: [
              { name: '基坑位移(mm)', type: 'line', smooth: true, data: mockData.hazards.pitSeries, markLine: { symbol: 'none', data: [{ yAxis: mockData.hazards.pitDispLimit }], lineStyle: { color: '#F87171', type: 'dashed' } } },
              { name: '高支模沉降(mm)', type: 'line', smooth: true, data: mockData.hazards.formSeries }
            ]
          });
        } else {
          topicChart.setOption({
            title: { text: '工种人数分布', textStyle: { color: '#E2F1FF', fontSize: 14 } },
            tooltip: { trigger: 'axis' }, grid: baseGrid(40, 24, 50, 30),
            xAxis: Object.assign({ type: 'category', data: mockData.labor.trades.map(function (t) { return t.name; }) }, BASE_AXIS),
            yAxis: Object.assign({ type: 'value' }, BASE_AXIS),
            series: [{ type: 'bar', barWidth: 36, itemStyle: { color: '#38BDF8' }, data: mockData.labor.trades.map(function (t) { return t.count; }) }]
          });
        }
      }, 80);
    }
  }

  function initTopicModal() {
    var btns = document.querySelectorAll('[data-topic]');
    for (var i = 0; i < btns.length; i++) btns[i].addEventListener('click', function () { openTopicModal(this.dataset.topic); });
    var closeBtn = $('topic-close');
    if (closeBtn) closeBtn.addEventListener('click', closeTopicModal);
    var dlg = $('topic-dialog');
    if (dlg) dlg.addEventListener('close', function () {
      if (topicChart) { try { topicChart.dispose(); } catch (e) { /* ignore */ } topicChart = null; }
    });
  }

  /* ================================================================ 算法实力视图（ECharts 训练曲线 + 官方图） */

  function modelEpochs(modelObj) { return (modelObj && Array.isArray(modelObj.epochs)) ? modelObj.epochs : []; }

  function lossChartOption(title, epochs) {
    return {
      tooltip: { trigger: 'axis' },
      grid: baseGrid(42, 20, 24, 30),
      xAxis: Object.assign({ type: 'category', name: '轮次', nameTextStyle: { color: '#8AA8C2' }, data: epochs.map(function (e) { return e.epoch; }), boundaryGap: false }, BASE_AXIS),
      yAxis: Object.assign({ type: 'value', scale: true, name: 'Loss' }, BASE_AXIS),
      series: [{
        name: title, type: 'line', smooth: true, symbol: 'none',
        lineStyle: { width: 2.2, color: '#38BDF8' },
        areaStyle: { color: 'rgba(56, 189, 248, 0.12)' },
        data: epochs.map(function (e) { return e.loss_total; })
      }]
    };
  }

  function metricChartOption(epochs) {
    return {
      color: ['#FBBF24', '#38BDF8', '#34D399'],
      tooltip: { trigger: 'axis', valueFormatter: function (v) { return v == null ? '-' : Number(v).toFixed(4); } },
      legend: { data: ['mAP@0.5', 'Precision P', 'Recall R'], top: 0, right: 0, itemWidth: 12, itemHeight: 8, textStyle: { color: '#B7D7EE', fontSize: 11 } },
      grid: baseGrid(40, 20, 34, 28),
      xAxis: Object.assign({ type: 'category', name: '轮次', nameTextStyle: { color: '#8AA8C2' }, data: epochs.map(function (e) { return e.epoch; }), boundaryGap: false }, BASE_AXIS),
      yAxis: Object.assign({ type: 'value', min: 0, max: 1 }, BASE_AXIS),
      series: [
        { name: 'mAP@0.5', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 2.4 }, data: epochs.map(function (e) { return e.map50; }) },
        { name: 'Precision P', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 1.6 }, data: epochs.map(function (e) { return e.precision; }) },
        { name: 'Recall R', type: 'line', smooth: true, symbol: 'none', lineStyle: { width: 1.6 }, data: epochs.map(function (e) { return e.recall; }) }
      ]
    };
  }

  function isAlgoDialogOpen() {
    var d = $('algo-dialog');
    return !!(d && d.open);
  }

  function openAlgoDialog() {
    var d = $('algo-dialog');
    if (!d) return;
    openDialog(d);
    renderAlgoGallery();
    setTimeout(function () {
      renderAlgoCharts(true);
      resizeVisibleCharts();
    }, 40);
  }

  function renderAlgoCharts(force) {
    if (!lastStatusData || !isAlgoDialogOpen()) return;
    var models = lastStatusData.models || {};
    var ppe = modelEpochs(models.PPE), fire = modelEpochs(models.FireSmoke);
    var sig = JSON.stringify([
      ppe.length, ppe.length ? ppe[ppe.length - 1].loss_total : 0,
      fire.length, fire.length ? fire[fire.length - 1].loss_total : 0
    ]);
    if (!force && sig === lastAlgoSig) return;
    lastAlgoSig = sig;

    var c1 = getChart('chart-loss-ppe'); if (c1) c1.setOption(lossChartOption('PPE Loss', ppe), true);
    var c2 = getChart('chart-loss-fire'); if (c2) c2.setOption(lossChartOption('FireSmoke Loss', fire), true);
    var c3 = getChart('chart-metric-ppe'); if (c3) c3.setOption(metricChartOption(ppe), true);
    var c4 = getChart('chart-metric-fire'); if (c4) c4.setOption(metricChartOption(fire), true);
    setText('algo-chart-time', '更新于 ' + new Date().toTimeString().slice(0, 8));
    resizeVisibleCharts();
  }

  function renderAlgoGallery() {
    var thumbs = $('report-gallery') ? $('report-gallery').querySelectorAll('.report-thumb') : [];
    for (var i = 0; i < thumbs.length; i++) {
      var img = thumbs[i].querySelector('img');
      if (!img) continue;
      var file = img.dataset.reportFile;
      var url = '/dashboard/assets/report/' + algoModelTab + '_' + file;
      if (img.getAttribute('src') !== url) img.src = url;
      var cap = thumbs[i].querySelector('figcaption');
      var baseTitle = cap ? cap.textContent : '';
      thumbs[i].dataset.fullTitle = algoModelTab + ' · ' + baseTitle;
    }
    var tabs = document.querySelectorAll('.algo-tab');
    for (var j = 0; j < tabs.length; j++) tabs[j].classList.toggle('active', tabs[j].dataset.algoModel === algoModelTab);
  }

  function initAlgorithmView() {
    var openBtn = $('mon-algo-open');
    if (openBtn) openBtn.addEventListener('click', openAlgoDialog);
    var closeBtn = $('algo-close');
    if (closeBtn) closeBtn.addEventListener('click', function () { closeDialog($('algo-dialog')); });
    var rBtn = $('algo-refresh-charts');
    if (rBtn) rBtn.addEventListener('click', function () { renderAlgoCharts(true); showToast('训练曲线已刷新', 'info', '刷新完成'); });

    var tabs = document.querySelectorAll('.algo-tab');
    for (var i = 0; i < tabs.length; i++) {
      tabs[i].addEventListener('click', function () {
        algoModelTab = this.dataset.algoModel;
        renderAlgoGallery();
      });
    }
    var thumbs = $('report-gallery') ? $('report-gallery').querySelectorAll('.report-thumb') : [];
    for (var j = 0; j < thumbs.length; j++) {
      thumbs[j].addEventListener('click', function () {
        var img = this.querySelector('img');
        if (!img || !img.getAttribute('src')) return;
        setText('ip-title', this.dataset.fullTitle || '报告大图');
        var big = $('ip-img');
        if (big) big.src = img.getAttribute('src');
        openDialog($('image-preview-dialog'));
      });
    }
    var ipClose = $('ip-close');
    if (ipClose) ipClose.addEventListener('click', function () { closeDialog($('image-preview-dialog')); });
  }

  /* ================================================================ 历史弹窗（保留查询/分页/证据/CSV 全功能） */

  var historyState = {
    page: 0, limit: 20, total: 0, items: [], loading: false, reqSeq: 0, selectedIndex: -1,
    overrideRange: null
  };

  function toIsoTime(value) {
    if (!value) return '';
    var d = new Date(value);
    return isNaN(d.getTime()) ? '' : d.toISOString();
  }

  function buildHistoryUrl() {
    var params = new URLSearchParams();
    params.set('limit', String(historyState.limit));
    params.set('offset', String(historyState.page * historyState.limit));
    var typeVal = $('history-type') ? $('history-type').value : '';
    var sourceVal = $('history-source') ? $('history-source').value.trim() : '';
    if (typeVal) params.set('type', typeVal);
    if (sourceVal) params.set('source', sourceVal);
    var closure = $('history-closure-filter') ? $('history-closure-filter').value : '';
    if (closure) params.set('closure_status', closure);
    if (historyState.overrideRange) {
      params.set('start', historyState.overrideRange.start);
      params.set('end', historyState.overrideRange.end);
    } else {
      var st = toIsoTime($('history-start') && $('history-start').value);
      var en = toIsoTime($('history-end') && $('history-end').value);
      if (st) params.set('start', st);
      if (en) params.set('end', en);
    }
    return '/api/alerts?' + params.toString();
  }

  function historyPages() {
    var limit = historyState.limit > 0 ? historyState.limit : 20;
    return Math.max(1, Math.ceil((historyState.total || 0) / limit));
  }

  function updateHistoryPagination() {
    var pages = historyPages();
    var page = Math.min(Math.max(0, historyState.page), pages - 1);
    setText('history-page', '第 ' + (page + 1) + ' / ' + pages + ' 页 · 共 ' + (historyState.total || 0) + ' 条');
    var prev = $('history-prev'), next = $('history-next');
    if (prev) prev.disabled = historyState.loading || historyState.page <= 0;
    if (next) next.disabled = historyState.loading || historyState.page + 1 >= pages;
  }

  function renderHistoryMessage(text, cols) {
    var tbody = $('history-list');
    if (!tbody) return;
    clearEl(tbody);
    var tr = makeEl('tr'), td = makeEl('td', 'empty', text);
    td.colSpan = cols || 9;
    tr.appendChild(td);
    tbody.appendChild(tr);
  }

  function getFilteredHistoryItems() {
    // 筛选和分页均在告警数据库执行。
    return historyState.items.map(function (it, idx) { return { item: it, rawIdx: idx }; });
  }

  function renderHistoryRows() {
    var tbody = $('history-list');
    if (!tbody) return;
    clearEl(tbody);
    var rowsData = getFilteredHistoryItems();
    if (!rowsData.length) {
      renderHistoryMessage('暂无符合条件的历史记录', 9);
      return;
    }
    rowsData.forEach(function (entry) {
      var item = entry.item || {};
      var tr = document.createElement('tr');
      tr.dataset.index = String(entry.rawIdx);
      if (entry.rawIdx === historyState.selectedIndex) tr.classList.add('selected');
      var st = D.getClosureRecord(String(item.event_id || '')).status;
      var cells = [
        item.timestamp != null ? String(item.timestamp) : '-',
        alertLabel(item),
        item.class != null && item.class !== '' ? String(item.class) : '-',
        fmtConf(item.conf),
        item.source != null && item.source !== '' ? String(item.source) : '-',
        item.track_id != null && item.track_id !== '' ? String(item.track_id) : '-',
        item.event_id != null ? String(item.event_id) : '-',
        item.status != null && item.status !== '' ? String(item.status) : '-'
      ];
      cells.forEach(function (text) { tr.appendChild(makeEl('td', null, text)); });
      var tdC = document.createElement('td');
      tdC.dataset.role = 'history-closure-cell';
      tdC.appendChild(makeEl('span', 'closure-pill ' + st, CLOSURE_TEXT[st]));
      tr.appendChild(tdC);

      tr.addEventListener('click', function () { selectHistoryItem(entry.rawIdx, tr); });
      tbody.appendChild(tr);
    });
  }

  function syncHistoryClosureCells() {
    var tbody = $('history-list');
    if (!tbody) return;
    var trs = tbody.querySelectorAll('tr[data-index]');
    for (var i = 0; i < trs.length; i++) {
      var tr = trs[i];
      var item = historyState.items[Number(tr.dataset.index)];
      var td = tr.querySelector('[data-role="history-closure-cell"]');
      if (item && td && item.event_id) {
        var st = D.getClosureRecord(String(item.event_id)).status;
        clearEl(td);
        td.appendChild(makeEl('span', 'closure-pill ' + st, CLOSURE_TEXT[st]));
      }
    }
  }

  function selectHistoryItem(idx, tr) {
    var item = historyState.items[idx];
    if (!item) return;
    historyState.selectedIndex = idx;
    var tbody = $('history-list');
    if (tbody) {
      var sels = tbody.querySelectorAll('tr.selected');
      for (var i = 0; i < sels.length; i++) sels[i].classList.remove('selected');
    }
    if (tr) tr.classList.add('selected');
    renderHistoryDetail(item);
  }

  function renderHistoryDetail(item) {
    var detail = $('history-detail');
    if (!detail) return;
    clearEl(detail);
    if (!item || typeof item !== 'object') { detail.textContent = '点击左侧任意记录查看详情与处置'; return; }

    var labels = { event_id: '记录编号', track_id: '会话目标编号', timestamp: '发生时间', alert_type: '告警类型', type: '类型', class: '识别类别', conf: '置信度', source: '来源', frame: '帧号', status: '检测状态', model: '检测模型', bbox: '检测框坐标' };
    var preferred = ['event_id', 'track_id', 'timestamp', 'alert_type', 'class', 'conf', 'source', 'frame', 'status', 'model'];
    preferred.forEach(function (k) {
      if (Object.prototype.hasOwnProperty.call(item, k)) {
        var line = makeEl('div', 'history-detail-row');
        line.textContent = (labels[k] || k) + '：' + (k === 'conf' ? fmtConf(item[k]) : String(item[k] == null ? '-' : item[k]));
        detail.appendChild(line);
      }
    });

    // 历史记录处置编辑器放在证据图上方，打开详情即可处置
    var rec = D.getClosureRecord(String(item.event_id || ''));
    var box = makeEl('div', 'hd-editor');
    box.appendChild(makeEl('h4', null, '处置闭环（数据库持久化）'));
    var r1 = makeEl('div', 'hd-editor-row');
    var sel = document.createElement('select');
    sel.innerHTML = '<option value="unprocessed">未处理</option><option value="processing">处理中</option><option value="closed">已闭环</option>';
    sel.value = rec.status;
    var opInput = document.createElement('input');
    opInput.type = 'text'; opInput.placeholder = '处置人'; opInput.value = rec.operator || '';
    r1.appendChild(sel); r1.appendChild(opInput);
    box.appendChild(r1);
    var note = document.createElement('textarea');
    note.rows = 2; note.placeholder = '处置备注'; note.value = rec.note || '';
    box.appendChild(note);
    var btn = makeEl('button', null, '保存处置状态');
    btn.type = 'button';
    btn.addEventListener('click', function () {
      if (!item.event_id) { showToast('该记录缺少 event_id', 'warning', '提示'); return; }
      btn.disabled = true;
      D.saveClosureRecord(String(item.event_id), { status: sel.value, operator: opInput.value.trim() || '值班安全员', note: note.value }).then(function () {
        refreshClosureViews();
        refreshTodayAlerts(true);
        if ($('history-closure-filter').value) loadHistory();
        else renderHistoryRows();
        btn.textContent = '已保存 ✓';
        setTimeout(function () { btn.textContent = '保存处置状态'; }, 1500);
      }).catch(function (err) {
        showToast('保存失败：' + err.message, 'warning', '处置未保存');
      }).then(function () { btn.disabled = false; });
    });
    box.appendChild(btn);
    detail.appendChild(box);

    if (typeof item.snapshot_url === 'string' && /^\/evidence\/[0-9a-f]{32}\.jpg$/.test(item.snapshot_url)) {
      var evidence = document.createElement('img');
      evidence.src = item.snapshot_url;
      evidence.alt = '告警证据图';
      evidence.className = 'history-evidence';
      detail.appendChild(evidence);
    }
  }

  function loadHistory() {
    var req = ++historyState.reqSeq;
    historyState.loading = true;
    renderHistoryMessage('加载中…', 9);
    updateHistoryPagination();
    return fetch(buildHistoryUrl(), { cache: 'no-store', headers: { 'Accept': 'application/json' } })
      .then(function (res) {
        if (!res || !res.ok) throw new Error('HTTP ' + (res && res.status != null ? res.status : 'error'));
        return res.json();
      })
      .then(function (data) {
        if (req !== historyState.reqSeq) return;
        var items = Array.isArray(data.items) ? data.items : [];
        var total = isFiniteNumber(data.total) ? Number(data.total) : items.length;
        D.rememberClosureRecords(items);
        historyState.items = items;
        historyState.total = total;
        historyState.selectedIndex = -1;
        var maxPage = Math.max(0, Math.ceil(total / historyState.limit) - 1);
        if (historyState.page > maxPage && total > 0) {
          historyState.page = maxPage;
          historyState.loading = false;
          loadHistory();
          return;
        }
        renderHistoryRows();
        setText('history-detail', items.length ? '点击左侧任意记录查看详情与处置' : '暂无记录');
      })
      .catch(function (err) {
        if (req !== historyState.reqSeq) return;
        renderHistoryMessage('加载失败：' + (err && err.message ? err.message : String(err)), 9);
      })
      .then(function () {
        if (req === historyState.reqSeq) { historyState.loading = false; updateHistoryPagination(); }
      });
  }

  function openHistory(todayOnly) {
    var dialog = $('history-dialog');
    openDialog(dialog);
    historyState.page = 0;
    historyState.selectedIndex = -1;
    if (todayOnly) {
      var range = D.getTodayRange();
      historyState.overrideRange = { start: range.start, end: range.end };
      if ($('history-start')) $('history-start').value = range.ymd + 'T00:00';
      if ($('history-end')) $('history-end').value = range.ymd + 'T23:59';
      setText('history-detail', '当前为今日告警区间（北京时间 ' + range.ymd + '）');
    } else {
      historyState.overrideRange = null;
    }
    loadHistory();
  }

  function searchHistory() {
    historyState.page = 0;
    historyState.overrideRange = null; // 手动查询时使用表单时间
    historyState.selectedIndex = -1;
    loadHistory();
  }

  function csvEscape(value) {
    var s = value == null ? '' : (typeof value === 'object' ? JSON.stringify(value) : String(value));
    s = s.replace(/"/g, '""');
    if (/[",\r\n]/.test(s)) s = '"' + s + '"';
    return s;
  }

  function exportCurrentPageCsv() {
    if (!historyState.items.length) { showToast('当前页暂无可导出的历史记录', 'info', '提示'); return; }
    var keys = ['event_id', 'track_id', 'timestamp', 'alert_type', 'type', 'class', 'conf', 'source', 'frame', 'status', 'closure_status', 'closure_operator', 'closure_note'];
    var lines = [keys.map(csvEscape).join(',')];
    historyState.items.forEach(function (item) {
      var it = item || {};
      var rec = D.getClosureRecord(String(it.event_id || ''));
      var obj = {};
      keys.forEach(function (k) {
        if (k === 'closure_status') obj[k] = CLOSURE_TEXT[rec.status] || rec.status;
        else if (k === 'closure_operator') obj[k] = rec.operator;
        else if (k === 'closure_note') obj[k] = rec.note;
        else obj[k] = it[k];
      });
      lines.push(keys.map(function (k) { return csvEscape(obj[k]); }).join(','));
    });
    var csv = '\uFEFF' + lines.join('\r\n');
    var blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url; a.download = 'alerts-page-' + (historyState.page + 1) + '.csv';
    a.style.display = 'none';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  function initHistory() {
    if ($('history-open')) $('history-open').addEventListener('click', function (ev) { if (ev && ev.preventDefault) ev.preventDefault(); openHistory(false); });
    if ($('ov-open-history')) $('ov-open-history').addEventListener('click', function () { openHistory(false); });
    if ($('kpi-card-alerts')) $('kpi-card-alerts').addEventListener('click', function () { openHistory(true); });
    if ($('history-today-btn')) $('history-today-btn').addEventListener('click', function () { openHistory(true); });
    if ($('history-close')) $('history-close').addEventListener('click', function () { closeDialog($('history-dialog')); });
    if ($('history-search')) $('history-search').addEventListener('click', searchHistory);
    if ($('history-export')) $('history-export').addEventListener('click', exportCurrentPageCsv);
    var importBtn = $('history-legacy-import');
    if (importBtn && D.getLegacyClosureInfo().count) {
      importBtn.hidden = false;
      importBtn.addEventListener('click', function () {
        importBtn.disabled = true;
        D.importLegacyClosures().then(function (result) {
          showToast('已迁移 ' + result.imported + ' 条，数据库已有 ' + result.skipped + ' 条，未找到告警 ' + result.missing + ' 条', 'success', '旧版记录迁移');
          loadHistory();
          refreshStatus();
          refreshTodayAlerts(true);
        }).catch(function (err) {
          showToast('迁移未完成：' + err.message + '。可重新尝试，已有数据库记录会自动跳过。', 'warning', '迁移失败');
        }).then(function () { importBtn.disabled = false; });
      });
    }
    if ($('history-closure-filter')) $('history-closure-filter').addEventListener('change', function () { historyState.page = 0; loadHistory(); });
    if ($('history-prev')) $('history-prev').addEventListener('click', function () {
      if (historyState.loading || historyState.page <= 0) return;
      historyState.page -= 1; loadHistory();
    });
    if ($('history-next')) $('history-next').addEventListener('click', function () {
      if (historyState.loading || historyState.page + 1 >= historyPages()) return;
      historyState.page += 1; loadHistory();
    });
    ['history-source', 'history-start', 'history-end'].forEach(function (id) {
      var el = $(id);
      if (el) {
        el.addEventListener('input', function () { historyState.overrideRange = null; });
        el.addEventListener('keydown', function (ev) { if (ev.key === 'Enter') { if (ev.preventDefault) ev.preventDefault(); searchHistory(); } });
      }
    });
  }

  /* ================================================================ 时钟与启动 */

  function updateClock() {
    setText('clock', new Date().toLocaleString('zh-CN', { hour12: false }));
  }

  function init() {
    fitScreen();
    ovAlertList = createIncrementalList('ov-alerts', 'ov-new-alerts-pill');
    monAlertList = createIncrementalList('alerts', 'mon-new-alerts-pill');

    initToast();
    var legacy = D.getLegacyClosureInfo();
    if (legacy.count) showToast("发现 " + legacy.count + " 条旧浏览器处置记录，已保留原数据。可在告警历史中点击迁移旧处置记录。", "warning", "旧版处置记录");
    initRouting();
    initSandbox();
    initAlertDetail();
    initHistory();
    initTopicModal();
    initAlgorithmView();

    var ovZoom = $('ov-video-zoom'), monZoom = $('mon-video-zoom');
    if (ovZoom) ovZoom.addEventListener('click', function () { toggleVideoMaximize('ov-video-panel', 'ov-video-zoom'); });
    if (monZoom) monZoom.addEventListener('click', function () { toggleVideoMaximize('mon-video-panel', 'mon-video-zoom'); });
    document.addEventListener('keydown', function (ev) { if (ev.key === 'Escape') closeVideoMaximize(); });

    initPureToggle();
    updateClock();
    setInterval(updateClock, 1000);

    var resizeTimer = null;
    window.addEventListener('resize', function () {
      fitScreen();
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(resizeVisibleCharts, 120);
    });

    // 分流轮询：实时状态 1s；今日告警与闭环 2.5s；模拟数据 8s
    refreshStatus();
    setInterval(refreshStatus, 1000);

    refreshTodayAlerts();
    setInterval(refreshTodayAlerts, 2500);

    refreshMockData(true);
    setInterval(function () { refreshMockData(false); }, 8000);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
