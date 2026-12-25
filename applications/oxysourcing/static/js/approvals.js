// Cross-pool Approvals page.
//
// Shows every pool that has pending patch-tray items, oldest-pending
// first. Each pool block renders its runs the same way the Eval page's
// inline tray does — share the action-icon / row-rendering helpers
// inline rather than depending on eval.js (which is wrapped in an IIFE).

let approvalsState = { byPool: [], pages: {} /* pool_id -> tray data */ };

const filter = {
    poolId: null,
    requester: '',
};

function getInitialFilters() {
    const params = new URLSearchParams(window.location.search);
    if (params.get('pool_id')) filter.poolId = params.get('pool_id');
    if (params.get('requester')) filter.requester = params.get('requester');
}

function actionIcon(t) {
    if (t === 'add_descriptors') return '<span class="ai-patch-icon ai-patch-add">+</span>';
    if (t === 'remove_descriptor') return '<span class="ai-patch-icon ai-patch-remove">−</span>';
    if (t === 'promote_test_query') return '<span class="ai-patch-icon ai-patch-promote">↑</span>';
    return '<span class="ai-patch-icon">·</span>';
}

function actionDescription(action) {
    if (!action) return '';
    const tt = action.type;
    const target = escHtml(action.resource_name || action.resource_id || '?');
    const t = i18n.t.bind(i18n);

    if (tt === 'add_descriptors') {
        const descs = (action.descriptors || []).map(d => `<code class="tray-desc">${escHtml(d)}</code>`).join(' ');
        return `<div class="tray-action-card">
            <span class="tray-action-verb tray-action-add">${escHtml(t('opt.action_add'))}</span>
            <span class="tray-action-phrase">${descs}</span>
            <span class="tray-action-arrow">→</span>
            <span class="tray-action-resource" title="${target}">📦 ${target}</span>
        </div>`;
    }
    if (tt === 'remove_descriptor') {
        return `<div class="tray-action-card">
            <span class="tray-action-verb tray-action-remove">${escHtml(t('opt.action_remove'))}</span>
            <span class="tray-action-phrase"><code class="tray-desc">${escHtml(action.descriptor || '')}</code></span>
            <span class="tray-action-arrow">←</span>
            <span class="tray-action-resource" title="${target}">📦 ${target}</span>
            ${action.reason ? `<div class="tray-reason">${escHtml(action.reason)}</div>` : ''}
        </div>`;
    }
    if (tt === 'promote_test_query') {
        return `<div class="tray-action-card">
            <span class="tray-action-verb tray-action-promote">${escHtml(t('opt.action_promote'))}</span>
            <span class="tray-action-phrase"><code class="tray-desc">${escHtml(action.text || '')}</code></span>
            <span class="tray-action-arrow">→</span>
            <span class="tray-action-resource" title="${target}">📦 ${target}</span>
        </div>`;
    }
    return escHtml(JSON.stringify(action));
}

async function loadGlobal() {
    try {
        const summary = await API.getGlobalPatchTraySummary();
        approvalsState.byPool = summary.by_pool || [];
        renderSummary(summary);
        await loadAllPoolTrays();
        renderResults();
        loadStaleSection();
        if (typeof refreshApprovalsBadge === 'function') refreshApprovalsBadge();
    } catch (e) {
        showToast(e.message || 'Load failed', 'error');
    }
}

// ===== Stale resources section =====
//
// Pulls /api/resources/stale for every pool the user has access to, then
// renders a per-pool block under the patch tray. "Approval" here means a
// human deliberately ack'ing the deletion — we never auto-prune.
const STALE_DAYS = 30;
let staleByPool = {};   // pool_id -> { pool_name, stale: [...] }

async function loadStaleSection() {
    try {
        const pools = await API.getPools();
        const fetches = pools.map(async p => {
            try {
                const data = await API.getStaleResources(p.id, STALE_DAYS);
                if ((data.stale || []).length) {
                    staleByPool[p.id] = { pool_name: p.name, stale: data.stale };
                } else {
                    delete staleByPool[p.id];
                }
            } catch (e) { /* silent — not every pool is reachable */ }
        });
        await Promise.all(fetches);
        renderStaleSection();
    } catch (e) { /* silent */ }
}

function renderStaleSection() {
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    let $section = $('#approvals-stale-section');
    if (!$section.length) {
        // Insert just below the patch-tray results so reviewers see it
        // after they've worked through the AI-proposed patches.
        $('#approvals-results').after('<div id="approvals-stale-section"></div>');
        $section = $('#approvals-stale-section');
    }
    const pools = Object.entries(staleByPool);
    if (!pools.length) { $section.empty(); return; }
    const total = pools.reduce((s, [, v]) => s + v.stale.length, 0);
    $section.html(`
        <div class="approvals-stale-header" id="stale">
            <span class="approvals-stale-icon">🕒</span>
            <span class="approvals-stale-title">${escHtml(t('approvals.stale_section_title'))}</span>
            <span class="approvals-stale-subtitle">${escHtml(window.i18n ? window.i18n.tf('approvals.stale_section_subtitle', { n: total, days: STALE_DAYS }) : `${total} stale candidate(s)`)}</span>
        </div>
        ${pools.map(([pid, v]) => renderStalePoolBlock(pid, v)).join('')}
    `);
}

function renderStalePoolBlock(poolId, payload) {
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const rows = payload.stale.map(r => {
        const lastSeen = r.last_recall_ts
            ? new Date(r.last_recall_ts).toLocaleDateString()
            : t('approvals.stale_never');
        const lifetime = r.lifetime_recall_count || 0;
        return `
            <tr data-pool-id="${escHtml(poolId)}" data-resource-id="${escHtml(r.id)}" data-resource-name="${escHtml(r.name)}">
                <td>
                    <div class="stale-row-name">${escHtml(r.name)}</div>
                    <code class="stale-row-id">${escHtml(r.id)}</code>
                </td>
                <td class="stale-row-meta">
                    <span class="stale-meta-label">${escHtml(t('approvals.stale_last_seen'))}</span> ${escHtml(lastSeen)}
                </td>
                <td class="stale-row-meta">
                    <span class="stale-meta-label">${escHtml(t('approvals.stale_lifetime'))}</span> ${lifetime}
                </td>
                <td class="stale-row-meta">
                    <span class="stale-meta-label">${escHtml(t('approvals.stale_descriptors'))}</span> ${r.descriptor_count}
                </td>
                <td class="stale-row-actions">
                    <a class="btn btn-sm" href="/resources.html?view=detail&id=${encodeURIComponent(r.id)}" title="${escHtml(t('approvals.stale_review_title'))}">${escHtml(t('approvals.stale_review'))}</a>
                    <button class="btn btn-sm btn-danger stale-row-delete">${escHtml(t('approvals.stale_delete'))}</button>
                </td>
            </tr>
        `;
    }).join('');
    return `
        <div class="approvals-pool-block" data-pool-id="${escHtml(poolId)}">
            <div class="approvals-pool-header">
                <span class="approvals-pool-name">${escHtml(payload.pool_name)}</span>
                <span class="approvals-pool-count">${escHtml(window.i18n ? window.i18n.tf('approvals.stale_count', { n: payload.stale.length }) : `${payload.stale.length} stale`)}</span>
            </div>
            <table class="tray-table stale-table">
                <thead>
                    <tr>
                        <th>${escHtml(t('approvals.stale_col_resource'))}</th>
                        <th>${escHtml(t('approvals.stale_col_last_seen'))}</th>
                        <th>${escHtml(t('approvals.stale_col_lifetime'))}</th>
                        <th>${escHtml(t('approvals.stale_col_descriptors'))}</th>
                        <th></th>
                    </tr>
                </thead>
                <tbody>${rows}</tbody>
            </table>
        </div>
    `;
}

async function loadAllPoolTrays() {
    // Per-pool fetches in parallel. The global summary already gave us
    // the list of pools that have ≥1 pending; we only fetch trays for
    // those.
    const pools = filter.poolId
        ? approvalsState.byPool.filter(p => p.pool_id === filter.poolId)
        : approvalsState.byPool;
    const fetches = pools.map(async p => {
        try {
            const _r = await fetch(`/api/patch_tray?pool_id=${encodeURIComponent(p.pool_id)}&status=pending`);
            if (!_r.ok) throw new Error(`${_r.status} patch tray failed`);
            const data = await _r.json();
            approvalsState.pages[p.pool_id] = data;
        } catch (e) {
            approvalsState.pages[p.pool_id] = { runs: [] };
        }
    });
    await Promise.all(fetches);
}

function renderSummary(summary) {
    const $s = $('#approvals-summary');
    const total = summary.total_pending || 0;
    const t = i18n.t.bind(i18n);
    if (!total) {
        $s.html(`<div class="approvals-empty">
            <div class="approvals-empty-icon">✓</div>
            <div class="approvals-empty-title">${escHtml(t('approvals.empty_title'))}</div>
            <div class="approvals-empty-hint">${escHtml(t('approvals.empty_hint'))}</div>
        </div>`);
        return;
    }
    const requesters = uniqueRequesters(summary.by_pool);
    const poolFilterHtml = `
        <label class="approvals-filter-label">
            <span>${escHtml(t('approvals.filter_pool'))}</span>
            <select id="approvals-filter-pool">
                <option value="">${escHtml(t('approvals.all_pools'))}</option>
                ${(summary.by_pool || []).map(p => `<option value="${escHtml(p.pool_id)}" ${filter.poolId === p.pool_id ? 'selected' : ''}>${escHtml(p.pool_name)} (${p.pending})</option>`).join('')}
            </select>
        </label>`;
    const requesterFilterHtml = requesters.length ? `
        <label class="approvals-filter-label">
            <span>${escHtml(t('approvals.filter_requester'))}</span>
            <select id="approvals-filter-requester">
                <option value="">${escHtml(t('approvals.all_requesters'))}</option>
                ${requesters.map(r => `<option value="${escHtml(r)}" ${filter.requester === r ? 'selected' : ''}>@${escHtml(r)}</option>`).join('')}
            </select>
        </label>` : '';
    $s.html(`
        <div class="approvals-summary-stats">
            <span class="approvals-stat-value">${escHtml(String(total))}</span>
            <span class="approvals-stat-label">${escHtml(i18n.tf('approvals.total_pending', { n: total }))}</span>
            <span class="approvals-stat-pools">${escHtml(i18n.tf('approvals.across_pools', { n: (summary.by_pool || []).length }))}</span>
        </div>
        <div class="approvals-filters">
            ${poolFilterHtml}
            ${requesterFilterHtml}
        </div>
    `);
}

function uniqueRequesters(byPool) {
    const set = new Set();
    Object.values(approvalsState.pages || {}).forEach(data => {
        (data.runs || []).forEach(run => {
            (run.patches || []).forEach(p => {
                if (p.requested_by) set.add(p.requested_by);
            });
        });
    });
    return [...set].sort();
}

function renderResults() {
    const $r = $('#approvals-results');
    const t = i18n.t.bind(i18n);
    const blocks = [];
    const pools = filter.poolId
        ? approvalsState.byPool.filter(p => p.pool_id === filter.poolId)
        : approvalsState.byPool;
    pools.forEach(p => {
        const data = approvalsState.pages[p.pool_id];
        if (!data) return;
        const runs = (data.runs || []).map(run => ({
            ...run,
            patches: (run.patches || []).filter(pt => {
                if (filter.requester && pt.requested_by !== filter.requester) return false;
                return pt.status === 'pending';
            }),
        })).filter(r => r.patches.length > 0);
        if (!runs.length) return;
        blocks.push(renderPoolBlock(p, runs));
    });
    if (!blocks.length) {
        $r.html(`<div class="approvals-empty-mini">${escHtml(t('approvals.no_match'))}</div>`);
        return;
    }
    $r.html(blocks.join(''));
}

function renderPoolBlock(p, runs) {
    const t = i18n.t.bind(i18n);
    const total = runs.reduce((s, r) => s + r.patches.length, 0);
    return `
        <div class="approvals-pool-block" data-pool-id="${escHtml(p.pool_id)}">
            <div class="approvals-pool-header">
                <span class="approvals-pool-name">${escHtml(p.pool_name)}</span>
                <span class="approvals-pool-count">${escHtml(i18n.tf('approvals.pool_pending', { n: total }))}</span>
                <span class="opt-panel-spacer"></span>
                <a class="btn btn-sm" href="/eval.html" title="${escHtml(t('approvals.open_in_eval_title'))}">${escHtml(t('approvals.open_in_eval'))}</a>
            </div>
            ${runs.map(run => renderRun(p.pool_id, run)).join('')}
        </div>
    `;
}

function renderRun(poolId, run) {
    const t = i18n.t.bind(i18n);
    const ts = run.created_at ? new Date(run.created_at).toLocaleString() : '';
    const requestedBy = (run.patches[0] || {}).requested_by || '';
    const reqChip = requestedBy
        ? ` · <span class="tray-actor-chip" title="${escHtml(t('opt.tray_requested_by'))}">@${escHtml(requestedBy)}</span>`
        : '';
    const rows = run.patches.map(p => {
        const a = p.action || {};
        return `
            <tr data-patch-id="${escHtml(p.id)}">
                <td><input type="checkbox" class="tray-row-cb" data-pool-id="${escHtml(poolId)}" data-patch-id="${escHtml(p.id)}"></td>
                <td>${actionIcon(a.type || p.action_type)}</td>
                <td>${actionDescription({ ...a, resource_name: p.resource_name })}</td>
                <td class="tray-meta">
                    <div class="tray-meta-line">"${escHtml(p.case_query || '')}"</div>
                    ${p.verdict ? `<div class="tray-meta-line"><span class="ai-diag-verdict ai-diag-verdict-${escHtml(String(p.verdict).split('_')[0])}">${escHtml(p.verdict)}</span></div>` : ''}
                </td>
                <td class="tray-actions">
                    <button class="btn btn-sm btn-primary tray-approve-one" data-pool-id="${escHtml(poolId)}" data-patch-id="${escHtml(p.id)}">${escHtml(t('btn.approve'))}</button>
                    <button class="btn btn-sm tray-reject-one" data-pool-id="${escHtml(poolId)}" data-patch-id="${escHtml(p.id)}">${escHtml(t('btn.reject'))}</button>
                </td>
            </tr>`;
    }).join('');
    return `
        <div class="tray-run" data-run-id="${escHtml(run.run_id)}" data-pool-id="${escHtml(poolId)}">
            <div class="tray-run-head">
                <span class="tray-run-title">${escHtml(t('opt.tray_run_label'))} <code>${escHtml((run.run_id || '').slice(0, 8))}</code></span>
                <span class="tray-run-meta">${run.patches.length} ${escHtml(t('opt.tray_pending'))} · ${ts}${reqChip}</span>
                <span class="opt-panel-spacer"></span>
                <button class="btn btn-sm tray-toggle-all" data-pool-id="${escHtml(poolId)}" data-run-id="${escHtml(run.run_id)}">${escHtml(t('opt.tray_select_all'))}</button>
                <button class="btn btn-sm btn-primary tray-approve-selected" data-pool-id="${escHtml(poolId)}" data-run-id="${escHtml(run.run_id)}" disabled>${escHtml(t('opt.tray_approve_selected'))}</button>
                <button class="btn btn-sm tray-reject-selected" data-pool-id="${escHtml(poolId)}" data-run-id="${escHtml(run.run_id)}" disabled>${escHtml(t('opt.tray_reject_selected'))}</button>
            </div>
            <table class="tray-table">
                <tbody>${rows}</tbody>
            </table>
        </div>
    `;
}

function selectedPatchIds(poolId, runId) {
    return $(`.tray-run[data-run-id="${runId}"][data-pool-id="${poolId}"] .tray-row-cb:checked`).map(function () {
        return $(this).data('patch-id');
    }).get();
}

function updateRunBulkButtons(poolId, runId) {
    const n = selectedPatchIds(poolId, runId).length;
    const $run = $(`.tray-run[data-run-id="${runId}"][data-pool-id="${poolId}"]`);
    $run.find('.tray-approve-selected').prop('disabled', n === 0)
        .text(n ? i18n.tf('opt.tray_approve_n', { n }) : i18n.t('opt.tray_approve_selected'));
    $run.find('.tray-reject-selected').prop('disabled', n === 0)
        .text(n ? i18n.tf('opt.tray_reject_n', { n }) : i18n.t('opt.tray_reject_selected'));
}

async function approve(poolId, ids) {
    if (!ids.length) return;
    try {
        const _r = await fetch(`/api/patch_tray/approve?pool_id=${encodeURIComponent(poolId)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ patch_ids: ids }),
        });
        if (!_r.ok) {
            const err = await _r.json().catch(() => ({}));
            throw new Error(err.detail || `${_r.status} approve failed`);
        }
        const resp = await _r.json();
        const a = (resp.applied || []).length;
        const s = (resp.skipped || []).length;
        showToast(a
            ? i18n.tf('approvals.applied_msg', { a, s })
            : i18n.tf('approvals.no_applied_msg', { s }),
            a ? 'success' : 'warning');
        await loadGlobal();
    } catch (e) {
        showToast(e.message || 'Approve failed', 'error');
    }
}

async function reject(poolId, ids) {
    if (!ids.length) return;
    try {
        const _r = await fetch(`/api/patch_tray/reject?pool_id=${encodeURIComponent(poolId)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ patch_ids: ids }),
        });
        if (!_r.ok) {
            const err = await _r.json().catch(() => ({}));
            throw new Error(err.detail || `${_r.status} reject failed`);
        }
        showToast(i18n.tf('approvals.rejected_msg', { n: ids.length }), 'info');
        await loadGlobal();
    } catch (e) {
        showToast(e.message || 'Reject failed', 'error');
    }
}

$(function () {
    getInitialFilters();
    loadGlobal();

    $('#approvals-refresh').on('click', loadGlobal);

    $(document).on('change', '#approvals-filter-pool', function () {
        filter.poolId = $(this).val() || null;
        renderResults();
    });
    $(document).on('change', '#approvals-filter-requester', function () {
        filter.requester = $(this).val() || '';
        renderResults();
    });

    $(document).on('change', '.tray-row-cb', function () {
        const $run = $(this).closest('.tray-run');
        updateRunBulkButtons($run.data('pool-id'), $run.data('run-id'));
    });
    $(document).on('click', '.tray-toggle-all', function () {
        const poolId = $(this).data('pool-id');
        const runId = $(this).data('run-id');
        const $run = $(`.tray-run[data-run-id="${runId}"][data-pool-id="${poolId}"]`);
        const $cbs = $run.find('.tray-row-cb');
        const allChecked = $cbs.length === $cbs.filter(':checked').length;
        $cbs.prop('checked', !allChecked);
        $(this).text(!allChecked ? i18n.t('opt.tray_deselect_all') : i18n.t('opt.tray_select_all'));
        updateRunBulkButtons(poolId, runId);
    });
    $(document).on('click', '.tray-approve-one', function () {
        approve($(this).data('pool-id'), [$(this).data('patch-id')]);
    });
    $(document).on('click', '.tray-reject-one', function () {
        reject($(this).data('pool-id'), [$(this).data('patch-id')]);
    });
    $(document).on('click', '.tray-approve-selected', function () {
        approve($(this).data('pool-id'), selectedPatchIds($(this).data('pool-id'), $(this).data('run-id')));
    });
    $(document).on('click', '.tray-reject-selected', function () {
        reject($(this).data('pool-id'), selectedPatchIds($(this).data('pool-id'), $(this).data('run-id')));
    });

    // Stale resource → delete (after confirm). Calls the existing
    // /api/resources/{id} DELETE endpoint, which is audit-logged.
    $(document).on('click', '.stale-row-delete', async function () {
        const $row = $(this).closest('tr');
        const poolId = $row.data('pool-id');
        const rid = $row.data('resource-id');
        const rname = $row.data('resource-name');
        const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
        const msg = window.i18n
            ? window.i18n.tf('approvals.stale_confirm', { name: rname })
            : `Delete stale resource "${rname}"?`;
        if (!await showConfirm(msg)) return;
        try {
            const resp = await fetch(`/api/resources/${encodeURIComponent(rid)}?pool_id=${encodeURIComponent(poolId)}`, {
                method: 'DELETE',
            });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            showToast(window.i18n ? window.i18n.tf('approvals.stale_deleted', { name: rname }) : `Deleted "${rname}"`, 'success');
            $row.remove();
            // If the pool block is now empty, drop it.
            const $block = $(`.approvals-pool-block[data-pool-id="${poolId}"]`).filter(function () {
                return $(this).find('.stale-table').length > 0;
            });
            if ($block.find('.stale-table tbody tr').length === 0) {
                $block.remove();
                delete staleByPool[poolId];
            } else if (staleByPool[poolId]) {
                staleByPool[poolId].stale = staleByPool[poolId].stale.filter(r => r.id !== rid);
            }
            // Refresh title count.
            renderStaleSection();
        } catch (e) {
            showToast(e.message || 'Delete failed', 'error');
        }
    });

    document.addEventListener('oxysourcing:lang-change', () => {
        renderResults();
        renderStaleSection();
    });
});
