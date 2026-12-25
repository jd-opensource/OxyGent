// --- Pool management ---
function getPoolId() {
    return localStorage.getItem('oxysourcing_pool_id') || '';
}

function setPoolId(id) {
    localStorage.setItem('oxysourcing_pool_id', id);
}

function poolParam() {
    const pid = getPoolId();
    return pid ? `pool_id=${encodeURIComponent(pid)}` : '';
}

function appendPool(url) {
    const p = poolParam();
    if (!p) return url;
    return url + (url.includes('?') ? '&' : '?') + p;
}

// --- Username (attribution-only "auth") ---
// We tag every API call with the user's name so audit log + patch tray can
// show "who did what". This is NOT real auth — anyone can change their
// localStorage username — it's collaboration plumbing for trusted internal
// teams. See app/main.py `_capture_actor_middleware` on the server side.
function getUsername() {
    return localStorage.getItem('oxysourcing_user') || '';
}
function setUsername(name) {
    const v = (name || '').trim().slice(0, 64);
    if (v) localStorage.setItem('oxysourcing_user', v);
    else localStorage.removeItem('oxysourcing_user');
}

// Patch global fetch + jQuery to attach X-OxySourcing-User on every request.
//
// HTTP headers are restricted to ISO-8859-1 — setting a header to a
// string containing CJK characters throws TypeError on `Headers.set()`,
// which would propagate from the patched fetch and silently break every
// API call on the page. So we percent-encode non-ASCII bytes before
// putting them on the wire. The server decodes via urllib.parse.unquote.
function _encodeHeaderValue(s) {
    if (!s) return '';
    // encodeURIComponent is the simplest way to get UTF-8 → %xx for any
    // non-ASCII character, and headers tolerate %xx as plain ASCII.
    try { return encodeURIComponent(s); }
    catch (e) { return ''; }
}

(function () {
    const _origFetch = window.fetch;
    window.fetch = function (input, init) {
        init = init || {};
        let headers;
        try {
            headers = new Headers(init.headers || {});
        } catch (e) {
            // If the caller already supplied a malformed Headers object
            // (e.g. with non-ASCII), fall back to a fresh empty one so
            // the request still goes out — better degraded than blank.
            headers = new Headers();
        }
        const u = _encodeHeaderValue(getUsername());
        if (u && !headers.has('X-OxySourcing-User')) {
            try { headers.set('X-OxySourcing-User', u); }
            catch (e) { /* should not happen post-encoding, but be defensive */ }
        }
        init.headers = headers;
        return _origFetch.call(this, input, init);
    };
    if (window.jQuery) {
        jQuery.ajaxPrefilter(function (opts, originalOpts, jqXHR) {
            const u = _encodeHeaderValue(getUsername());
            if (u) {
                try { jqXHR.setRequestHeader('X-OxySourcing-User', u); } catch (e) {}
            }
        });
    }
})();

// --- URL state helpers ---
function getUrlState() {
    const params = new URLSearchParams(window.location.search);
    const state = {};
    params.forEach((v, k) => { state[k] = v; });
    return state;
}

function setUrlState(updates, replace = false) {
    const params = new URLSearchParams(window.location.search);
    Object.entries(updates).forEach(([k, v]) => {
        if (v === null || v === undefined || v === '') params.delete(k);
        else params.set(k, v);
    });
    const qs = params.toString();
    const url = window.location.pathname + (qs ? '?' + qs : '');
    if (replace) history.replaceState(null, '', url);
    else history.pushState(null, '', url);
}

// --- API ---
const API = {
    async request(method, path, body = null) {
        const opts = { method, headers: { 'Content-Type': 'application/json' } };
        if (body) opts.body = JSON.stringify(body);
        let resp;
        try {
            resp = await fetch(appendPool(path), opts);
        } catch (e) {
            // fetch() rejects with TypeError ("Failed to fetch", localized as
            // "网络错误" in some browsers) for: server down, CORS, blocked,
            // aborted. The default message is opaque — surface the real cause.
            console.error('Network error', method, path, e);
            const label = (window.i18n ? window.i18n.t('common.network_error') : 'Network error');
            throw new Error(`${label} (${method} ${path}): ${e.message || e}`);
        }
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            // FastAPI 422 returns an array of validation errors — flatten it
            // so users see what's wrong instead of "[object Object]".
            let detail = err.detail;
            if (Array.isArray(detail)) {
                detail = detail.map(e => `${(e.loc || []).slice(1).join('.')}: ${e.msg}`).join('; ');
            } else if (typeof detail === 'object' && detail !== null) {
                detail = JSON.stringify(detail);
            }
            console.error('Request failed', method, path, resp.status, detail, err);
            const fallback = (window.i18n ? window.i18n.t('common.request_failed') : 'Request failed');
            throw new Error(`${resp.status} ${detail || fallback}`);
        }
        if (resp.status === 204) return null;
        return resp.json();
    },
    // Pool APIs (no pool_id injection)
    async getPools() {
        const resp = await fetch('/api/pools');
        if (!resp.ok) throw new Error(`${resp.status} ${resp.statusText}`);
        return resp.json();
    },
    async createPool(data) {
        const resp = await fetch('/api/pools', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || `${resp.status} create pool failed`);
        }
        return resp.json();
    },
    async deletePool(id) {
        const resp = await fetch(`/api/pools/${id}`, { method: 'DELETE' });
        if (!resp.ok) throw new Error(`${resp.status} delete pool failed`);
    },
    async getPoolStats(id) {
        const resp = await fetch(`/api/pools/${id}/stats`);
        if (!resp.ok) throw new Error(`${resp.status} pool stats failed`);
        return resp.json();
    },
    async getPoolHealth(id) {
        const resp = await fetch(`/api/pools/${id}/health`);
        if (!resp.ok) throw new Error(`${resp.status} pool health failed`);
        return resp.json();
    },
    async getPoolAutopilotStatus(id) {
        const resp = await fetch(`/api/pools/${id}/autopilot/status`);
        if (!resp.ok) throw new Error(`${resp.status} autopilot status failed`);
        return resp.json();
    },
    async getGlobalPatchTraySummary() {
        const resp = await fetch('/api/patch_tray/global_summary');
        if (!resp.ok) throw new Error(`${resp.status} patch tray summary failed`);
        return resp.json();
    },
    async getStaleResources(poolId, days = 30) {
        const resp = await fetch(`/api/resources/stale?pool_id=${encodeURIComponent(poolId)}&days=${days}`);
        if (!resp.ok) throw new Error(`${resp.status} stale resources failed`);
        return resp.json();
    },
    async getCoverageGaps(poolId, windowDays = 7, opts = {}) {
        const refresh = opts.refresh ? '&refresh=true' : '';
        const limit = opts.limit ? `&limit=${opts.limit}` : '';
        const resp = await fetch(`/api/coverage_gaps?pool_id=${encodeURIComponent(poolId)}&window_days=${windowDays}${limit}${refresh}`);
        if (!resp.ok) throw new Error(`${resp.status} coverage gaps failed`);
        return resp.json();
    },
    explainRecall(opts) {
        // POST /api/recall/explain — see app/main.py for the body shape.
        // Pool id comes from the caller's localStorage; everything else
        // (queries, resource_ids, top_k) is opts.
        const body = {
            queries: opts.queries || [],
            top_k: opts.top_k || 5,
        };
        if (opts.resource_ids) body.resource_ids = opts.resource_ids;
        return this.request('POST', '/api/recall/explain', body);
    },
    getEvalBreakdown(evalId, groupBy = 'tag') {
        return this.request('GET', `/api/eval_history/${encodeURIComponent(evalId)}/breakdown?group_by=${encodeURIComponent(groupBy)}`);
    },
    getEvalRegressionCheck(opts = {}) {
        const params = new URLSearchParams();
        if (opts.threshold != null) params.set('recall_drop_threshold', opts.threshold);
        const q = params.toString();
        return this.request('GET', '/api/eval_history/regression_check' + (q ? '?' + q : ''));
    },
    clusterEvalFailures(evalId, mode = 'intercepting_resource') {
        return this.request('POST', `/api/eval_history/${encodeURIComponent(evalId)}/cluster_failures?mode=${encodeURIComponent(mode)}`, {});
    },
    async getPoolStorage(id) {
        const resp = await fetch(`/api/pools/${id}/storage`);
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || 'Storage describe failed');
        }
        return resp.json();
    },
    async getPoolVectors(id, opts = {}) {
        const params = new URLSearchParams();
        if (opts.page) params.set('page', opts.page);
        if (opts.page_size) params.set('page_size', opts.page_size);
        if (opts.search) params.set('search', opts.search);
        if (opts.vec_type) params.set('vec_type', opts.vec_type);
        if (opts.resource_id) params.set('resource_id', opts.resource_id);
        if (opts.include_vector) params.set('include_vector', 'true');
        if (opts.vector_preview_dims) params.set('vector_preview_dims', opts.vector_preview_dims);
        const qs = params.toString();
        const resp = await fetch(`/api/pools/${id}/vectors${qs ? '?' + qs : ''}`);
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || 'Vector list failed');
        }
        return resp.json();
    },
    async listEndpoints(poolId) {
        const resp = await fetch(`/api/pools/${poolId}/endpoints`);
        if (!resp.ok) return [];
        return resp.json();
    },
    async createEndpoint(poolId, data) {
        const resp = await fetch(`/api/pools/${poolId}/endpoints`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || 'Create endpoint failed');
        }
        return resp.json();
    },
    async updateEndpoint(poolId, epId, data) {
        const resp = await fetch(`/api/pools/${poolId}/endpoints/${epId}`, {
            method: 'PUT', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || 'Update endpoint failed');
        }
        return resp.json();
    },
    async deleteEndpoint(poolId, epId) {
        const resp = await fetch(`/api/pools/${poolId}/endpoints/${epId}`, { method: 'DELETE' });
        if (!resp.ok) throw new Error(`${resp.status} delete endpoint failed`);
    },
    async validateFilterExpression(poolId, filterExpression) {
        const resp = await fetch(`/api/pools/${poolId}/endpoints/validate`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ filter_expression: filterExpression }),
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || `${resp.status} validate failed`);
        }
        return resp.json();
    },
    // Resource APIs
    getResources(tag, page = 1, pageSize = 20, search = null) {
        let q = `?page=${page}&page_size=${pageSize}`;
        if (tag) q += `&tag=${encodeURIComponent(tag)}`;
        if (search) q += `&search=${encodeURIComponent(search)}`;
        return this.request('GET', `/api/resources${q}`);
    },
    getResource(id) { return this.request('GET', `/api/resources/${id}`); },
    createResource(data) { return this.request('POST', '/api/resources', data); },
    batchCreateResources(data) { return this.request('POST', '/api/resources/batch', data); },
    importSampleResources() { return this.request('POST', '/api/resources/import_sample'); },
    exportResources(format = 'json', tag = null) {
        let q = `?format=${format}`;
        if (tag) q += `&tag=${encodeURIComponent(tag)}`;
        return this.request('GET', `/api/resources/export${q}`);
    },
    batchUpdateTags(resourceIds, addTags, removeTags) {
        return this.request('POST', '/api/resources/batch_tags', { resource_ids: resourceIds, add_tags: addTags, remove_tags: removeTags });
    },
    batchDeleteResources(resourceIds) {
        return this.request('POST', '/api/resources/batch_delete', { resource_ids: resourceIds });
    },
    deleteRecallEntry(entryId) {
        return this.request('DELETE', `/api/recall_history/${entryId}`);
    },
    getResourceHealth(id) { return this.request('GET', `/api/resources/${id}/health`); },
    abTestDescriptors(id, candidateDescriptors, topN = 5) {
        return this.request('POST', `/api/resources/${id}/ab_test`, { candidate_descriptors: candidateDescriptors, top_n: topN });
    },
    updateResource(id, data) { return this.request('PUT', `/api/resources/${id}`, data); },
    deleteResource(id) { return this.request('DELETE', `/api/resources/${id}`); },
    addDescriptors(id, descriptors) { return this.request('POST', `/api/resources/${id}/descriptors`, { descriptors }); },
    removeDescriptor(id, idx) { return this.request('DELETE', `/api/resources/${id}/descriptors/${idx}`); },
    addTestQueries(id, test_queries) { return this.request('POST', `/api/resources/${id}/test_queries`, { test_queries }); },
    removeTestQuery(id, idx) { return this.request('DELETE', `/api/resources/${id}/test_queries/${idx}`); },
    convertTestQueryToDescriptor(id, index) { return this.request('POST', `/api/resources/${id}/convert_test_query_to_descriptor`, { index }); },
    convertDescriptorToTestQuery(id, index) { return this.request('POST', `/api/resources/${id}/convert_descriptor_to_test_query`, { index }); },
    recall(query, topK, opts = {}) {
        // opts: { endpointId?: string, filterExpression?: string, params?: object }
        const body = { query, top_k: topK };
        if (opts.filterExpression) body.filter_expression = opts.filterExpression;
        if (opts.params && Object.keys(opts.params).length) body.params = opts.params;
        const params = new URLSearchParams();
        if (opts.endpointId) params.set('endpoint_id', opts.endpointId);
        let path = '/api/recall';
        const qs = params.toString();
        if (qs) {
            path += '?' + qs;
        }
        return this.request('POST', path, body);
    },
    getRecallStats(opts = {}) {
        const params = new URLSearchParams();
        if (opts.window_hours) params.set('window_hours', opts.window_hours);
        if (opts.bucket_minutes) params.set('bucket_minutes', opts.bucket_minutes);
        if (opts.low_confidence_threshold != null) params.set('low_confidence_threshold', opts.low_confidence_threshold);
        if (opts.endpoint_id) params.set('endpoint_id', opts.endpoint_id);
        const q = params.toString();
        return this.request('GET', '/api/recall_stats' + (q ? '?' + q : ''));
    },
    runEval(topN, note = '') { return this.request('POST', '/api/eval', { top_n: topN, note }); },
    getEvalHistory(limit = 50) { return this.request('GET', `/api/eval_history?limit=${limit}`); },
    deleteEvalResult(id) { return this.request('DELETE', `/api/eval_history/${id}`); },
    async getAuditLogs(limit = 50, offset = 0, action = null, poolId = null) {
        let q = `?limit=${limit}&offset=${offset}`;
        if (action) q += `&action=${encodeURIComponent(action)}`;
        if (poolId) q += `&pool_id=${encodeURIComponent(poolId)}`;
        // Audit logs don't auto-inject pool_id (they're global)
        const resp = await fetch(`/api/audit_logs${q}`);
        if (!resp.ok) throw new Error(`${resp.status} audit logs failed`);
        return resp.json();
    },
    async generateCandidates(data) {
        const resp = await fetch('/api/generate_candidates', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || `${resp.status} generate candidates failed`);
        }
        return resp.json();
    },
    // L2 AI features
    aiDraftResource(idea) {
        return this.request('POST', '/api/ai/draft_resource', { idea });
    },
    aiDiagnoseFailure(payload) {
        return this.request('POST', '/api/ai/diagnose_failure', payload);
    },
    aiApplyPatch(actions) {
        return this.request('POST', '/api/ai/apply_patch', { actions });
    },
    nearestDescriptors(query, topK) {
        return this.request('GET', `/api/nearest_descriptors?query=${encodeURIComponent(query)}&top_k=${topK}`);
    },
    getTags() { return this.request('GET', '/api/tags'); },
    getVisualization(dims, query) {
        let q = `?dimensions=${dims}`;
        if (query) q += `&query=${encodeURIComponent(query)}`;
        return this.request('GET', `/api/vectors/visualization${q}`);
    }
};

// --- Utilities ---
const TAG_PALETTE = [
    '#42a5f5', '#66bb6a', '#ab47bc', '#ffa726',
    '#ef5350', '#26c6da', '#ec407a', '#8d6e63',
    '#5c6bc0', '#78909c', '#d4e157', '#29b6f6',
];
const _tagColorCache = {};

function _loadCustomTagColors() {
    try { return JSON.parse(localStorage.getItem('oxysourcing_tag_colors') || '{}'); }
    catch (e) { return {}; }
}
function _saveCustomTagColors(obj) {
    localStorage.setItem('oxysourcing_tag_colors', JSON.stringify(obj));
}
function setTagColor(tag, color) {
    const colors = _loadCustomTagColors();
    if (color) colors[tag.toLowerCase()] = color;
    else delete colors[tag.toLowerCase()];
    _saveCustomTagColors(colors);
    _tagColorCache[tag.toLowerCase()] = color || null;
}
function getTagColor(tag) {
    const key = tag.toLowerCase();
    const custom = _loadCustomTagColors();
    if (custom[key]) return custom[key];
    if (_tagColorCache[key]) return _tagColorCache[key];
    let hash = 0;
    for (let i = 0; i < key.length; i++) hash = key.charCodeAt(i) + ((hash << 5) - hash);
    const color = TAG_PALETTE[Math.abs(hash) % TAG_PALETTE.length];
    _tagColorCache[key] = color;
    return color;
}
function renderTags(tags) {
    return tags.map(t => {
        const c = getTagColor(t);
        return `<span class="tag" style="color:${c};border-color:${c};background:${c}1a;">${escHtml(t)}</span>`;
    }).join('');
}
function escHtml(str) { const d = document.createElement('div'); d.textContent = str || ''; return d.innerHTML; }

// Reusable empty-state component. Returns an HTML string
// that callers can splice into `$container.html(...)`. Keep the contract
// simple: icon (emoji-as-string), title, optional hint, optional `action`
// of `{label, href}` or `{label, onclick}`.
function renderEmptyState(opts) {
    const icon = opts.icon || '📭';
    const title = opts.title || '';
    const hint = opts.hint || '';
    const action = opts.action;
    let actionHtml = '';
    if (action) {
        if (action.href) {
            actionHtml = `<div class="empty-state-actions"><a class="btn btn-primary btn-sm" href="${escHtml(action.href)}">${escHtml(action.label)}</a></div>`;
        } else if (action.onclick) {
            actionHtml = `<div class="empty-state-actions"><button type="button" class="btn btn-primary btn-sm" data-empty-action="${escHtml(action.onclick)}">${escHtml(action.label)}</button></div>`;
        }
    }
    return `
        <div class="empty-state-onboarding">
            <div class="empty-state-icon">${escHtml(icon)}</div>
            <div class="empty-state-title">${escHtml(title)}</div>
            ${hint ? `<div class="empty-state-hint">${escHtml(hint)}</div>` : ''}
            ${actionHtml}
        </div>
    `;
}
// Delegate clicks on `data-empty-action` buttons to the named global fn.
$(document).on('click', '[data-empty-action]', function () {
    const fn = $(this).attr('data-empty-action');
    if (window[fn] && typeof window[fn] === 'function') window[fn]();
});

// Highlight search keyword inside escaped HTML string. Returns HTML.
function highlightKw(text, kw) {
    const escaped = escHtml(text || '');
    if (!kw) return escaped;
    const k = kw.trim();
    if (!k) return escaped;
    const re = new RegExp(k.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
    return escaped.replace(re, m => `<mark class="search-hl">${m}</mark>`);
}

// --- Clipboard helper (works on HTTP too) ---
function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
        return navigator.clipboard.writeText(text);
    }
    // Fallback for non-HTTPS: hidden textarea + execCommand
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.cssText = 'position:fixed;left:-9999px;';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } catch (_) {}
    document.body.removeChild(ta);
    return Promise.resolve();
}

// --- Date/time helpers (single source of truth) ---
function fmtTime(iso) {
    if (!iso) return '';
    try { return new Date(iso).toLocaleString(); } catch (e) { return iso; }
}

// Compact "N <unit> ago" string for log/history rows. Falls back to a
// localized full date for events older than ~30 days. i18n-aware: uses
// pool.card.ago_* keys (originally added for autopilot pills).
function relativeTime(iso) {
    if (!iso) return '';
    let then;
    try { then = new Date(iso).getTime(); } catch (e) { return ''; }
    if (!then || isNaN(then)) return '';
    const sec = Math.max(0, Math.round((Date.now() - then) / 1000));
    const tf = window.i18n ? window.i18n.tf.bind(window.i18n) : (k, v) => `${v.n} ${k}`;
    if (sec < 60) return tf('pool.card.ago_seconds', { n: sec });
    const min = Math.round(sec / 60);
    if (min < 60) return tf('pool.card.ago_minutes', { n: min });
    const hr = Math.round(min / 60);
    if (hr < 48) return tf('pool.card.ago_hours', { n: hr });
    const d = Math.round(hr / 24);
    if (d < 30) return tf('pool.card.ago_days', { n: d });
    // Older than a month: fall back to the absolute date so users don't
    // see "57d ago" which is harder to scan.
    try { return new Date(iso).toLocaleDateString(); } catch (e) { return iso; }
}

// --- Nav + Pool Selector ---
let _poolReady = null;

function initNav() {
    const path = window.location.pathname;
    // Highlight the current page in the left sidebar. The data-page attr
    // matches `path` exactly (or is "/" for the index).
    document.querySelectorAll('.app-sidebar-nav a, .app-sidebar-foot-link').forEach(a => {
        const dp = a.getAttribute('data-page');
        if (!dp) return;
        if (dp === '/' && (path === '/' || path === '/index.html')) a.classList.add('active');
        else if (dp !== '/' && path === dp) a.classList.add('active');
    });

    // Restore the collapsed/expanded preference from localStorage. We use
    // a body data-attribute (rather than a class) because the CSS
    // variables that drive sidebar width key off it.
    const collapsed = localStorage.getItem('oxysourcing_sidebar_collapsed') === '1';
    document.body.setAttribute('data-sidebar', collapsed ? 'collapsed' : 'expanded');

    // Collapse / expand toggle inside the sidebar foot.
    const collapseBtn = document.getElementById('app-sidebar-collapse');
    if (collapseBtn) {
        collapseBtn.addEventListener('click', () => {
            const isCollapsed = document.body.getAttribute('data-sidebar') === 'collapsed';
            const next = isCollapsed ? 'expanded' : 'collapsed';
            document.body.setAttribute('data-sidebar', next);
            localStorage.setItem('oxysourcing_sidebar_collapsed', next === 'collapsed' ? '1' : '0');
            const labelKey = next === 'collapsed' ? 'nav.expand' : 'nav.collapse';
            const label = window.i18n ? window.i18n.t(labelKey) : (next === 'collapsed' ? 'Expand sidebar' : 'Collapse sidebar');
            collapseBtn.setAttribute('aria-label', label);
            collapseBtn.setAttribute('title', label);
        });
    }

    // Floating mobile hamburger (only visible <768px), toggles off-canvas drawer.
    const ham = document.getElementById('app-mobile-hamburger');
    if (ham) {
        ham.addEventListener('click', (e) => {
            e.stopPropagation();
            const isOpen = document.body.getAttribute('data-sidebar') === 'open';
            document.body.setAttribute('data-sidebar', isOpen ? 'expanded' : 'open');
        });
    }
    // Close drawer when a sidebar link is tapped or the backdrop is clicked.
    document.querySelectorAll('.app-sidebar-nav a, .app-sidebar-foot-link').forEach(a => {
        a.addEventListener('click', () => {
            if (document.body.getAttribute('data-sidebar') === 'open') {
                document.body.setAttribute('data-sidebar', 'expanded');
            }
        });
    });
    document.addEventListener('click', (e) => {
        if (document.body.getAttribute('data-sidebar') !== 'open') return;
        const sidebar = document.getElementById('app-sidebar');
        if (sidebar && !sidebar.contains(e.target) && e.target !== ham) {
            document.body.setAttribute('data-sidebar', 'expanded');
        }
    });

    // Render the username chip on the topbar. Click → prompt to change.
    injectUserChip();
    // Ambient "you have N pending approvals" indicator on every page.
    refreshApprovalsBadge();
}

// Tiny badge rendered inside the Approvals sidebar link. Refreshed on
// nav init + every 60s; no-ops when the API call fails. The legacy
// More-menu paint was removed when we migrated to the left sidebar.
let _approvalsBadgeTimer = null;
async function refreshApprovalsBadge() {
    try {
        const data = await API.getGlobalPatchTraySummary();
        const total = data.total_pending || 0;
        document.querySelectorAll('a[data-page="/approvals.html"]').forEach(a => {
            const existing = a.querySelector('.nav-badge');
            if (existing) existing.remove();
            if (total > 0) {
                const span = document.createElement('span');
                span.className = 'nav-badge';
                span.textContent = total > 99 ? '99+' : String(total);
                a.appendChild(span);
            }
        });
    } catch (e) { /* silent */ }
    if (_approvalsBadgeTimer) clearTimeout(_approvalsBadgeTimer);
    _approvalsBadgeTimer = setTimeout(refreshApprovalsBadge, 60000);
}

function injectUserChip() {
    // The chip + lang switch share the bottom-of-sidebar account row.
    // Both injectors target .app-sidebar-account; we lay out the row as
    // [user-chip flex:1] [lang-switch] in the CSS.
    const tools = document.querySelector('.app-sidebar-account');
    if (!tools || tools.querySelector('.nav-user-chip')) return;
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'nav-user-chip';
    chip.title = 'Click to change your name. Used for attribution in audit log + patch tray.';
    function paint() {
        const name = getUsername();
        chip.classList.toggle('is-anon', !name);
        chip.innerHTML = name
            ? `<span class="nav-user-icon">👤</span><span class="nav-user-name"></span>`
            : `<span class="nav-user-icon">👤</span><span class="nav-user-name" data-i18n="nav.sign_in">Sign in</span>`;
        if (name) chip.querySelector('.nav-user-name').textContent = name;
        if (window.i18n && window.i18n.apply) window.i18n.apply(chip);
    }
    chip.addEventListener('click', async () => {
        const cur = getUsername();
        const next = window.prompt(
            window.i18n ? window.i18n.t('nav.username_prompt') : 'Your name (used for attribution in audit log + patch tray):',
            cur || ''
        );
        if (next === null) return;
        setUsername(next);
        paint();
    });
    // Order in tools section: pool selector first, then lang switch, then
    // user chip. We just append; injectSwitcher places the lang switch
    // before us at its own time.
    tools.appendChild(chip);
    paint();
}

async function initPoolSelector() {
    const pools = await API.getPools();
    const $sel = $('#pool-selector');
    if (!pools.length) {
        $sel.html('<option value="">No pools — create one</option>');
        $sel.attr('title', 'No pools available');
        $sel.one('mousedown focus', () => { window.location.href = '/pools.html'; });
        return;
    }
    const current = getPoolId();
    let html = '';
    let currentName = '';
    pools.forEach(p => {
        const sel = p.id === current ? 'selected' : '';
        // Show only the pool name in the dropdown — the backend info
        // (vearch/triton) is noise for daily use. Keep it in the tooltip
        // for the rare case someone needs it.
        const tooltip = `${p.name} (${p.vector_backend}/${p.embedding_backend})`;
        if (p.id === current) currentName = p.name;
        html += `<option value="${p.id}" ${sel} title="${escHtml(tooltip)}">${escHtml(p.name)}</option>`;
    });
    $sel.html(html);
    // If no pool selected or selected pool doesn't exist, pick first
    if (!current || !pools.find(p => p.id === current)) {
        setPoolId(pools[0].id);
        $sel.val(pools[0].id);
        currentName = pools[0].name;
    }
    $sel.attr('title', currentName);
}

function waitForPool() {
    if (!_poolReady) _poolReady = initPoolSelector();
    return _poolReady;
}

// Cached current pool object (includes custom_fields). Refreshed on pool change.
let _currentPoolObj = null;
async function getCurrentPool() {
    const pid = getPoolId();
    if (!pid) return null;
    if (_currentPoolObj && _currentPoolObj.id === pid) return _currentPoolObj;
    try {
        const pools = await API.getPools();
        _currentPoolObj = pools.find(p => p.id === pid) || null;
        return _currentPoolObj;
    } catch (e) {
        return null;
    }
}

// --- Pool change pub/sub (no full reload) ---
const _poolChangeListeners = [];
function onPoolChange(fn) { _poolChangeListeners.push(fn); }
function _firePoolChange(newId) {
    _currentPoolObj = null;  // invalidate cached pool object
    _poolChangeListeners.forEach(fn => { try { fn(newId); } catch (e) { console.error(e); } });
}

// --- Keyboard shortcuts (global) ---
const _keyHandlers = []; // [{key, fn, desc}]
function registerShortcut(key, fn, desc) { _keyHandlers.push({ key, fn, desc }); }
function _shouldIgnoreKey(e) {
    const t = e.target;
    if (!t) return false;
    const tag = (t.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return true;
    if (t.isContentEditable) return true;
    return false;
}

$(function () {
    initNav();
    _poolReady = initPoolSelector();
    $('#pool-selector').on('change', function () {
        const newId = $(this).val();
        setPoolId(newId);
        // Update tooltip
        const text = $(this).find('option:selected').text();
        $(this).attr('title', text);
        // Toast-on-change so the user gets explicit confirmation that the
        // switch landed (the selector itself is the source of truth;
        // the redundant nav pill was removed).
        const optName = ($(this).find('option:selected').attr('title') || text || '').replace(/\s*\([^)]*\)\s*$/, '');
        showToast(
            (window.i18n ? window.i18n.t('nav.current_pool') : 'Pool') + ': ' + optName,
            'info', 1800,
        );
        // Notify page-specific listeners instead of full reload
        if (_poolChangeListeners.length) {
            _firePoolChange(newId);
        } else {
            // No page listeners: fall back to reload for pages we haven't refactored
            location.reload();
        }
    });

    // Toast container
    $('body').append('<div id="toast-container"></div>');

    // Confirm modal
    $('body').append(`
        <div class="confirm-modal" id="confirm-modal">
            <div class="confirm-modal-box">
                <div class="confirm-modal-msg" id="confirm-modal-msg"></div>
                <div class="confirm-modal-actions">
                    <button class="btn btn-sm" id="confirm-cancel">Cancel</button>
                    <button class="btn btn-sm" id="confirm-discard" style="display:none;">Discard</button>
                    <button class="btn btn-sm btn-primary" id="confirm-ok">Confirm</button>
                </div>
            </div>
        </div>
    `);

    // Global keyboard shortcut dispatch
    $(document).on('keydown', function (e) {
        // Esc handled even in input fields
        if (e.key === 'Escape') {
            const escHandlers = _keyHandlers.filter(h => h.key === 'Escape');
            for (const h of escHandlers) {
                if (h.fn(e) === true) { e.preventDefault(); return; }
            }
        }
        if (_shouldIgnoreKey(e)) return;
        // Build key string: include cmd/ctrl/shift modifiers
        const mods = [];
        if (e.metaKey || e.ctrlKey) mods.push('mod');
        if (e.shiftKey) mods.push('shift');
        const k = mods.concat([e.key.toLowerCase()]).join('+');
        const single = e.key.toLowerCase();
        for (const h of _keyHandlers) {
            if (h.key === k || h.key === single) {
                if (h.fn(e) === true) { e.preventDefault(); return; }
            }
        }
    });
});

// --- Toast notifications ---
function showToast(message, type = 'info', duration = 3000) {
    const $toast = $(`<div class="toast toast-${type}">${escHtml(message)}</div>`);
    $('#toast-container').append($toast);
    setTimeout(() => $toast.addClass('show'), 10);
    setTimeout(() => {
        $toast.removeClass('show');
        setTimeout(() => $toast.remove(), 300);
    }, duration);
}

// --- Add query to resource (descriptors / candidates / test_queries) ---
// Shared by Recall and Eval pages so the UI behaves identically.
// Labels come from i18n at call time so they switch with the language.
function _addTargetLabel(target) {
    const key = 'addto.target.' + target;
    const v = window.i18n ? window.i18n.t(key) : null;
    if (v && v !== key) return v;
    return ({ descriptors: 'Descriptor', candidates: 'Candidate', test_queries: 'Test Query' })[target] || target;
}
function renderAddToButtons(resourceId, query) {
    const q = escHtml(query);
    const t = (k, fb) => (window.i18n ? window.i18n.t(k) : fb);
    return `
        <button class="btn btn-sm btn-add-to" data-rid="${resourceId}" data-target="descriptors" data-query="${q}">${escHtml(t('recall.add_descriptor', '+ Descriptor'))}</button>
        <button class="btn btn-sm btn-add-to" data-rid="${resourceId}" data-target="candidates" data-query="${q}">${escHtml(t('recall.add_candidate', '+ Candidate'))}</button>
        <button class="btn btn-sm btn-add-to" data-rid="${resourceId}" data-target="test_queries" data-query="${q}">${escHtml(t('recall.add_test_query', '+ Test Query'))}</button>
    `;
}
async function addQueryToResource(resourceId, target, query, $btn) {
    const orig = $btn ? $btn.html() : null;
    if ($btn) $btn.prop('disabled', true).html('...');
    try {
        const resource = await API.getResource(resourceId);
        if (!resource) {
            showToast(window.i18n ? window.i18n.t('common.resource_not_found') : 'Resource not found', 'error');
            if ($btn) $btn.prop('disabled', false).html(orig);
            return;
        }
        const targetListMap = {
            descriptors: resource.descriptors || [],
            candidates: resource.candidates || [],
            test_queries: resource.test_queries || [],
        };
        const currentList = targetListMap[target] || [];
        const key = (query || '').trim().toLowerCase();
        const isDup = currentList.some(s => (s || '').trim().toLowerCase() === key);
        const label = _addTargetLabel(target);
        if (isDup) {
            showToast(window.i18n ? window.i18n.tf('common.already_in', {label, name: resource.name}) : `Already in ${label} of "${resource.name}".`, 'warning');
            if ($btn) $btn.prop('disabled', false).html(orig);
            return;
        }
        const update = {};
        if (target === 'descriptors') {
            update.descriptors = [...resource.descriptors, query];
        } else if (target === 'candidates') {
            update.candidates = [...(resource.candidates || []), query];
        } else if (target === 'test_queries') {
            update.test_queries = [...resource.test_queries, query];
        }
        await API.updateResource(resourceId, update);
        showToast(window.i18n ? window.i18n.tf('common.added_to', {label, name: resource.name}) : `Added to ${label} of "${resource.name}"`, 'success');
        if ($btn) $btn.addClass('btn-added').html('Added ✓');
    } catch (e) {
        showToast(e.message, 'error');
        if ($btn) $btn.prop('disabled', false).html(orig);
    }
}

// --- Nav bar particle animation (tech-flavored ambient effect) ---
$(function () {
    const $nav = $('.app-nav');
    if (!$nav.length || $nav.find('.nav-particles').length) return;
    const canvas = document.createElement('canvas');
    canvas.className = 'nav-particles';
    canvas.setAttribute('aria-hidden', 'true');
    $nav.prepend(canvas);

    const ctx = canvas.getContext('2d');
    const dpr = window.devicePixelRatio || 1;
    const accent = (getComputedStyle(document.documentElement).getPropertyValue('--accent') || '#6c63ff').trim();
    const accentRgb = hexToRgb(accent) || { r: 108, g: 99, b: 255 };

    let width = 0, height = 0;
    const particles = [];
    const PARTICLE_COUNT = 26;
    const LINK_DIST = 110;

    function resize() {
        const rect = canvas.getBoundingClientRect();
        width = rect.width;
        height = rect.height;
        canvas.width = Math.max(1, Math.round(width * dpr));
        canvas.height = Math.max(1, Math.round(height * dpr));
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function spawn() {
        return {
            x: Math.random() * width,
            y: Math.random() * height,
            vx: (Math.random() - 0.5) * 0.35,
            vy: (Math.random() - 0.5) * 0.25,
            r: 0.8 + Math.random() * 1.4,
            phase: Math.random() * Math.PI * 2,
        };
    }

    function init() {
        resize();
        particles.length = 0;
        for (let i = 0; i < PARTICLE_COUNT; i++) particles.push(spawn());
    }

    function step(t) {
        ctx.clearRect(0, 0, width, height);
        for (const p of particles) {
            p.x += p.vx;
            p.y += p.vy;
            if (p.x < -10) p.x = width + 10;
            if (p.x > width + 10) p.x = -10;
            if (p.y < -10) p.y = height + 10;
            if (p.y > height + 10) p.y = -10;
        }
        // Links
        for (let i = 0; i < particles.length; i++) {
            for (let j = i + 1; j < particles.length; j++) {
                const a = particles[i], b = particles[j];
                const dx = a.x - b.x, dy = a.y - b.y;
                const d = Math.sqrt(dx * dx + dy * dy);
                if (d < LINK_DIST) {
                    const alpha = (1 - d / LINK_DIST) * 0.35;
                    ctx.strokeStyle = `rgba(${accentRgb.r}, ${accentRgb.g}, ${accentRgb.b}, ${alpha})`;
                    ctx.lineWidth = 0.6;
                    ctx.beginPath();
                    ctx.moveTo(a.x, a.y);
                    ctx.lineTo(b.x, b.y);
                    ctx.stroke();
                }
            }
        }
        // Particles
        for (const p of particles) {
            const pulse = 0.6 + Math.sin(t * 0.0015 + p.phase) * 0.4;
            ctx.fillStyle = `rgba(${accentRgb.r}, ${accentRgb.g}, ${accentRgb.b}, ${0.55 * pulse})`;
            ctx.beginPath();
            ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
            ctx.fill();
            // Soft glow
            ctx.fillStyle = `rgba(${accentRgb.r}, ${accentRgb.g}, ${accentRgb.b}, ${0.12 * pulse})`;
            ctx.beginPath();
            ctx.arc(p.x, p.y, p.r * 3.5, 0, Math.PI * 2);
            ctx.fill();
        }
        rafId = requestAnimationFrame(step);
    }

    function hexToRgb(hex) {
        const m = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
        return m ? { r: parseInt(m[1], 16), g: parseInt(m[2], 16), b: parseInt(m[3], 16) } : null;
    }

    let rafId = null;
    init();
    rafId = requestAnimationFrame(step);

    let resizeTimer = null;
    $(window).on('resize', () => {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(resize, 120);
    });

    document.addEventListener('visibilitychange', () => {
        if (document.hidden) {
            if (rafId) cancelAnimationFrame(rafId);
            rafId = null;
        } else if (!rafId) {
            rafId = requestAnimationFrame(step);
        }
    });
});

// --- Custom confirm dialog ---
let _confirmResolve = null;

function showConfirm(message) {
    return new Promise(resolve => {
        _confirmResolve = resolve;
        $('#confirm-modal-msg').text(message);
        $('#confirm-discard').hide();
        $('#confirm-ok').removeClass('btn-primary').addClass('btn-danger').text('Confirm');
        $('#confirm-modal').addClass('active');
    });
}

// 3-way prompt for "you have unsaved changes" flows.
// Resolves to 'save' | 'discard' | 'cancel'.
function showSaveDiscardCancel(message) {
    return new Promise(resolve => {
        _confirmResolve = resolve;
        $('#confirm-modal-msg').text(message);
        $('#confirm-discard').show();
        $('#confirm-ok').removeClass('btn-danger').addClass('btn-primary').text('Save');
        $('#confirm-modal').addClass('active');
    });
}

$(document).on('click', '#confirm-ok', function () {
    $('#confirm-modal').removeClass('active');
    if (_confirmResolve) {
        const r = _confirmResolve;
        _confirmResolve = null;
        // Return 'save' for the 3-way modal (the 'save' button is reusing
        // #confirm-ok). The boolean variant treats 'save' truthy as `true`,
        // which is what showConfirm callers expect.
        r($('#confirm-discard').is(':visible') ? 'save' : true);
    }
});
$(document).on('click', '#confirm-discard', function () {
    $('#confirm-modal').removeClass('active');
    if (_confirmResolve) { _confirmResolve('discard'); _confirmResolve = null; }
});
$(document).on('click', '#confirm-cancel', function () {
    $('#confirm-modal').removeClass('active');
    if (_confirmResolve) {
        const r = _confirmResolve;
        _confirmResolve = null;
        r($('#confirm-discard').is(':visible') ? 'cancel' : false);
    }
});

// Close any open modal when the user clicks the dim backdrop.
// The .modal element fills the viewport and the .modal-content
// child is the actual dialog; if the click target IS the .modal element
// itself, the user clicked outside the dialog → close.
//
// We exclude #confirm-modal and #optimizer-modal because both have their
// own confirm/cancel flows that need to fire instead of a silent close.
$(document).on('click', '.modal.active', function (e) {
    if (!$(e.target).hasClass('modal')) return;  // Clicked inside the dialog.
    const id = $(this).attr('id');
    if (id === 'confirm-modal' || id === 'optimizer-modal') return;
    $(this).removeClass('active');
});

// --- Nav settings dropdown ---
$(function () {
    // If the active item is inside the settings menu, mark the trigger as active too.
    $('.nav-settings').each(function () {
        if ($(this).find('.nav-settings-menu a.active').length) {
            $(this).addClass('has-active');
        }
    });
});
$(document).on('click', '.nav-settings-btn', function (e) {
    e.stopPropagation();
    $(this).closest('.nav-settings').toggleClass('open');
});
$(document).on('click', function (e) {
    if (!$(e.target).closest('.nav-settings').length) {
        $('.nav-settings').removeClass('open');
    }
});

// ===== Custom-styled <select> dropdowns =====
// Native <select> popups are OS-rendered and can't be CSS-styled. To match
// the rest of the app's dark theme (see .export-menu), we wrap a select in
// a button + panel that mirrors its options. The original <select> stays
// in the DOM so existing $.val() reads, .on('change') handlers, and
// programmatic option rebuilds keep working unchanged.
function enhanceSelect(selectEl) {
    const $sel = $(selectEl);
    if (!$sel.length || $sel.data('css-wrapped')) return;
    $sel.data('css-wrapped', true);
    const $wrap = $('<div class="css-select"></div>');
    const $btn = $('<button type="button" class="css-select-btn"><span class="css-select-label"></span><span class="css-select-caret" aria-hidden="true"></span></button>');
    const $menu = $('<div class="css-select-menu"></div>');
    // Inherit width / class hints so per-page sizing still works.
    if (selectEl.className) $wrap.addClass(selectEl.className.replace(/\bcss-select\S*/g, ''));
    if (selectEl.id) $wrap.attr('data-for', selectEl.id);
    if (selectEl.title) $btn.attr('title', selectEl.title);
    if (selectEl.disabled) $btn.prop('disabled', true);
    $sel.before($wrap);
    $wrap.append($sel.detach()).append($btn).append($menu);
    $sel.addClass('css-select-native');

    function syncLabel() {
        const $opt = $sel.find('option:selected');
        const txt = $opt.text() || $sel.attr('placeholder') || '';
        $btn.find('.css-select-label').text(txt);
        $btn.attr('title', $opt.attr('title') || txt);
    }

    function rebuildMenu() {
        const cur = $sel.val();
        const items = [];
        $sel.find('option').each(function () {
            const v = $(this).attr('value') ?? $(this).val();
            const t = $(this).text();
            const sel = (v === cur) ? ' is-active' : '';
            const dis = $(this).prop('disabled') ? ' disabled' : '';
            items.push(`<button type="button" class="css-select-item${sel}" data-value="${escHtml(v == null ? '' : String(v))}" ${dis ? 'disabled' : ''}>${escHtml(t)}</button>`);
        });
        $menu.html(items.join(''));
    }

    function positionMenu() {
        // Render the menu in viewport coordinates so it escapes any ancestor
        // with `overflow: clip|hidden|auto` (e.g. .mine-list which clips its
        // table to keep rounded corners). Anchor under the button, flip to
        // above if it would overflow the viewport.
        const r = $btn[0].getBoundingClientRect();
        const menu = $menu[0];
        // Width: at least as wide as the trigger, but never narrower than
        // 160px so collapsed-sidebar pool menus are still readable.
        menu.style.minWidth = Math.max(r.width, 160) + 'px';
        // Reset before measuring so the natural height is correct.
        menu.style.maxHeight = '';
        menu.style.top = '0px';
        menu.style.left = '0px';
        const menuH = menu.offsetHeight;
        const vh = window.innerHeight;
        const spaceBelow = vh - r.bottom - 8;
        const spaceAbove = r.top - 8;
        let top, maxH;
        if (menuH <= spaceBelow || spaceBelow >= spaceAbove) {
            top = r.bottom + 4;
            maxH = Math.min(320, Math.max(120, spaceBelow));
        } else {
            // Flip above
            maxH = Math.min(320, Math.max(120, spaceAbove));
            top = r.top - 4 - Math.min(menuH, maxH);
        }
        menu.style.top = top + 'px';
        menu.style.maxHeight = maxH + 'px';
        // When the pool selector lives in the left sidebar (the current
        // layout), align the dropdown to the LEFT edge of the trigger so
        // the menu opens to the right — visible even in collapsed (56px)
        // state. The old right-alignment was for the top-bar era where
        // the selector sat on the right edge of the viewport.
        menu.style.left = r.left + 'px';
        menu.style.right = 'auto';
    }

    function open() {
        $('.css-select.open').not($wrap).removeClass('open');
        rebuildMenu();
        $wrap.addClass('open');
        // Now that .open is set the CSS `display: block` applies and we
        // can measure the menu's natural height.
        positionMenu();
        // Keep aligned during scroll/resize while open. Use capture so we
        // catch scrolls in any ancestor.
        window.addEventListener('scroll', positionMenu, true);
        window.addEventListener('resize', positionMenu);
    }

    function close() {
        if (!$wrap.hasClass('open')) return;
        $wrap.removeClass('open');
        window.removeEventListener('scroll', positionMenu, true);
        window.removeEventListener('resize', positionMenu);
    }

    $btn.on('click', function (e) {
        e.stopPropagation();
        if ($sel.prop('disabled')) return;
        if ($wrap.hasClass('open')) close(); else open();
    });
    $menu.on('click', '.css-select-item', function (e) {
        e.stopPropagation();
        if ($(this).is(':disabled')) return;
        const v = $(this).data('value');
        const newVal = v == null ? '' : String(v);
        if ($sel.val() !== newVal) {
            $sel.val(newVal).trigger('change');
        }
        close();
    });

    // Keep our facade in sync with whatever the rest of the app does to the
    // underlying <select>: option list edits + .val() updates fire 'change'
    // sometimes but not always, so we also poll on focus.
    $sel.on('change', syncLabel);
    // Pages that rebuild options programmatically (e.g. recall endpoint
    // list, pool selector) fire a custom 'options-changed' if they want;
    // listen to it. Fall back to a MutationObserver on <option> changes.
    const mo = new MutationObserver(() => { syncLabel(); if ($wrap.hasClass('open')) rebuildMenu(); });
    mo.observe(selectEl, { childList: true, subtree: true, attributes: true, attributeFilter: ['value', 'selected', 'disabled', 'title'] });

    syncLabel();
}

function enhanceSelectsIn(root) {
    const $r = $(root || document);
    $r.find('select').each(function () {
        if (this.classList.contains('css-select-skip')) return;
        enhanceSelect(this);
    });
}

// Close any open custom-select panel when clicking elsewhere.
$(document).on('click', function (e) {
    if (!$(e.target).closest('.css-select').length) {
        $('.css-select.open').removeClass('open');
    }
});

$(function () {
    // Initial sweep — pick up every <select> already in the DOM at boot.
    // Selects added later (modals, mine row actions) are enhanced via a
    // MutationObserver below.
    enhanceSelectsIn(document.body);
    const docMo = new MutationObserver(muts => {
        for (const m of muts) {
            for (const node of m.addedNodes) {
                if (node.nodeType !== 1) continue;
                if (node.tagName === 'SELECT') enhanceSelect(node);
                else node.querySelectorAll && node.querySelectorAll('select').forEach(enhanceSelect);
            }
        }
    });
    docMo.observe(document.body, { childList: true, subtree: true });
});
