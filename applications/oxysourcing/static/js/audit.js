let auditOffset = 0;
const AUDIT_PAGE_SIZE = 50;

// Per-action color + glyph. The audit row's color stripe + icon make
// it scannable at a glance — you should be able to tell "delete" from
// "create" without reading the badge text.
const ACTION_META = {
    create_resource: { color: '#66bb6a', icon: '＋' },
    update_resource: { color: '#42a5f5', icon: '✎' },
    delete_resource: { color: '#ef5350', icon: '✕' },
    batch_tags:      { color: '#ab47bc', icon: '#' },
    import:          { color: '#26c6da', icon: '↓' },
    export:          { color: '#78909c', icon: '↑' },
    run_eval:        { color: '#ffa726', icon: '▶' },
    delete_eval:     { color: '#ef5350', icon: '✕' },
    create_pool:     { color: '#5c6bc0', icon: '＋' },
    delete_pool:     { color: '#ec407a', icon: '✕' },
};
const DEFAULT_META = { color: '#888', icon: '•' };

// Pool id -> pool name cache, populated lazily so we can show "Tools (CN)"
// instead of an opaque 8-char id slice.
let _poolNameMap = null;
async function getPoolNameMap() {
    if (_poolNameMap) return _poolNameMap;
    try {
        const pools = await API.getPools();
        _poolNameMap = {};
        pools.forEach(p => { _poolNameMap[p.id] = p.name; });
    } catch (e) {
        _poolNameMap = {};
    }
    return _poolNameMap;
}

function tOrFallback(key, fallback) {
    const v = window.i18n ? window.i18n.t(key) : key;
    return (v === key) ? fallback : v;
}
function actionLabel(action) {
    return tOrFallback('audit.badge.' + action, action || '?');
}
function actionSubject(action) {
    return tOrFallback('audit.subject.' + action, tOrFallback('audit.subject.unknown', 'Action'));
}

function startOfDay(d) {
    const x = new Date(d);
    x.setHours(0, 0, 0, 0);
    return x.getTime();
}
function dayGroupLabel(iso) {
    if (!iso) return '';
    const today = startOfDay(new Date());
    const day = startOfDay(new Date(iso));
    const diff = Math.round((today - day) / 86400000);
    if (diff === 0) return tOrFallback('audit.group_today', 'Today');
    if (diff === 1) return tOrFallback('audit.group_yesterday', 'Yesterday');
    return new Date(iso).toLocaleDateString();
}
function timeOfDay(iso) {
    if (!iso) return '';
    try {
        return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    } catch (e) { return iso; }
}

function renderEntry(e, poolNameMap, showPoolChip) {
    const meta = ACTION_META[e.action] || DEFAULT_META;
    const badge = actionLabel(e.action);
    const subject = actionSubject(e.action);
    const target = e.target_name || tOrFallback('audit.no_target', '(no target)');
    const detail = e.detail || '';
    const poolName = e.pool_id ? (poolNameMap[e.pool_id] || tOrFallback('audit.unknown_pool', 'unknown pool')) : '';
    const poolChip = showPoolChip && poolName
        ? `<span class="audit-entry-pool" title="${escHtml(e.pool_id)}">${escHtml(window.i18n ? window.i18n.tf('audit.in_pool', {pool: poolName}) : 'in ' + poolName)}</span>`
        : '';
    return `
        <div class="audit-entry" style="--action-color:${meta.color};">
            <div class="audit-entry-icon" aria-hidden="true">${meta.icon}</div>
            <div class="audit-entry-main">
                <div class="audit-entry-line">
                    <span class="audit-entry-badge">${escHtml(badge)}</span>
                    <span class="audit-entry-subject">${escHtml(subject)}:</span>
                    <span class="audit-entry-target">${escHtml(target)}</span>
                    ${e.actor ? `<span class="audit-entry-actor" title="${escHtml(tOrFallback('audit.actor_title', 'Performed by'))}">@${escHtml(e.actor)}</span>` : ''}
                    ${poolChip}
                </div>
                ${detail ? `<div class="audit-entry-detail">${escHtml(detail)}</div>` : ''}
            </div>
            <div class="audit-entry-time" title="${escHtml(e.timestamp || '')}">${escHtml(timeOfDay(e.timestamp))}</div>
        </div>
    `;
}

function groupByDay(logs) {
    const groups = [];
    let cur = null;
    for (const e of logs) {
        const label = dayGroupLabel(e.timestamp);
        if (!cur || cur.label !== label) {
            cur = { label, items: [] };
            groups.push(cur);
        }
        cur.items.push(e);
    }
    return groups;
}

async function renderLogs(logs, append) {
    const $tl = $('#audit-timeline');
    if (!append && !logs.length) {
        const empty = tOrFallback('audit.no_logs_hint', 'No audit logs.');
        $tl.html(`<div class="audit-empty">${escHtml(empty)}</div>`);
        $('#audit-loadmore').hide();
        return;
    }
    const showPoolChip = !$('#audit-current-pool').is(':checked');
    const poolNameMap = await getPoolNameMap();
    const groups = groupByDay(logs);
    const html = groups.map(g => `
        <div class="audit-day">
            <div class="audit-day-label">${escHtml(g.label)}</div>
            <div class="audit-day-list">
                ${g.items.map(e => renderEntry(e, poolNameMap, showPoolChip)).join('')}
            </div>
        </div>
    `).join('');
    if (append) $tl.append(html); else $tl.html(html);
    $('#audit-loadmore').toggle(logs.length === AUDIT_PAGE_SIZE);
}

async function loadAudit(reset) {
    if (reset) auditOffset = 0;
    const action = $('#audit-action-filter').val() || null;
    const poolOnly = $('#audit-current-pool').is(':checked');
    const poolId = poolOnly ? getPoolId() : null;
    try {
        const logs = await API.getAuditLogs(AUDIT_PAGE_SIZE, auditOffset, action, poolId);
        await renderLogs(logs, !reset);
        auditOffset += logs.length;
    } catch (e) {
        showToast(e.message, 'error');
    }
}

$(function () {
    waitForPool().then(() => loadAudit(true));
    $('#audit-action-filter').on('change', () => loadAudit(true));
    $('#audit-current-pool').on('change', () => loadAudit(true));
    $('#btn-audit-refresh').on('click', () => loadAudit(true));
    $('#btn-audit-loadmore').on('click', () => loadAudit(false));
    // Re-render on language switch so action badges flip language live.
    document.addEventListener('oxysourcing:lang-change', () => loadAudit(true));
});
