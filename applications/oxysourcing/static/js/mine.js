// Query Mining (M2) — semantic clustering, LLM triage, coverage gaps.
// Production traffic → human-approved test_queries. Descriptors NEVER auto-modified.

let mineCurrentStatus = 'pending';
let mineCurrentTriage = '';            // '' | 'confident' | 'uncertain' | 'ambiguous' | 'uncovered' | 'new_intent'
let mineCounts = { pending: 0, applied: 0, rejected: 0, stale: 0 };
let mineTriageCounts = { confident: 0, uncertain: 0, ambiguous: 0, uncovered: 0, new_intent: 0 };
let mineAllPending = [];               // cached for client-side triage filtering
let mineResources = [];

async function loadResourceList() {
    try {
        const resp = await API.getResources(null, 1, 500);
        mineResources = resp.items || [];
    } catch (e) {
        console.error('failed to load resources', e);
        mineResources = [];
    }
}

function fmtTimeShort(iso) {
    if (!iso) return '—';
    try { return new Date(iso).toLocaleString(); } catch (_) { return iso; }
}

function pctOrDash(v) {
    if (v == null || isNaN(v)) return '—';
    return (v * 100).toFixed(1) + '%';
}

function escAttr(s) { return String(s == null ? '' : s).replace(/"/g, '&quot;'); }

// Triage badge labels are read fresh from i18n.t() at render time so they
// switch language live; only the icon + cls are static here.
const TRIAGE_BADGES = {
    confident: { icon: '🟢', key: 'mine.confident', cls: 'confident' },
    uncertain: { icon: '🟡', key: 'mine.uncertain', cls: 'uncertain' },
    ambiguous: { icon: '🟠', key: 'mine.ambiguous', cls: 'ambiguous' },
    uncovered: { icon: '🔴', key: 'mine.uncovered', cls: 'uncovered' },
};

async function runMining() {
    const $btn = $('#btn-mine-run');
    const $status = $('#mine-run-status');
    const window_days = parseInt($('#mine-window-days').val(), 10) || 7;
    const limit = parseInt($('#mine-limit').val(), 10) || 5000;
    const cluster_threshold = parseFloat($('#mine-cluster-threshold').val()) || 0.92;
    const redact_pii = $('#mine-redact').is(':checked');
    const use_llm = $('#mine-use-llm').is(':checked');

    $btn.prop('disabled', true).text(use_llm ? i18n.t('mine.running_with_llm') : i18n.t('mine.running_status'));
    $status.show().removeClass('ai-status-warn ai-status-err').addClass('ai-status-info')
           .text(use_llm ? i18n.t('mine.scanning_with_llm') : i18n.t('mine.scanning_history'));
    try {
        const summary = await API.request('POST', '/api/mine/run', {
            window_days, limit, redact_pii, cluster_threshold, use_llm,
        });
        const triageStr = summary.triage_counts
            ? Object.entries(summary.triage_counts).map(([k, v]) => `${k}=${v}`).join(' · ')
            : '';
        const llmStr = summary.use_llm
            ? ` · ${i18n.t('mine.summary_llm_calls')}: ${summary.llm_calls || 0} · ${i18n.t('mine.summary_new_intent')}: ${summary.new_intent_count || 0}`
            : '';
        const msg = i18n.tf('mine.summary_scanned', {raw: summary.raw_count}) + ' · '
                  + i18n.tf('mine.summary_after_filter', {n: summary.after_filter}) + ' · '
                  + i18n.tf('mine.summary_clusters', {n: summary.groups}) + ' · '
                  + i18n.tf('mine.summary_new_candidates', {n: summary.new_candidates})
                  + (triageStr ? ` · ${triageStr}` : '')
                  + llmStr
                  + (summary.skipped_already_pending ? ` · ${i18n.tf('mine.summary_already_pending', {n: summary.skipped_already_pending})}` : '');
        $status.removeClass('ai-status-info').addClass(summary.new_candidates > 0 ? 'ai-status-info' : 'ai-status-warn').text(msg);
        await loadCandidates();
        $('.mine-tab[data-status="pending"]').click();
    } catch (e) {
        $status.removeClass('ai-status-info').addClass('ai-status-err').text(e.message || String(e));
    } finally {
        $btn.prop('disabled', false).text(i18n.t('mine.run_btn'));
    }
}

async function loadCandidates() {
    try {
        const data = await API.request('GET', `/api/mine/candidates?status=${encodeURIComponent(mineCurrentStatus)}`);
        mineCounts = data.counts || mineCounts;
        for (const k of Object.keys(mineCounts)) {
            $(`#cnt-${k}`).text(mineCounts[k] || 0);
        }
        mineAllPending = data.candidates || [];
        // Tally triage counts (only meaningful for pending tab).
        const tc = { confident: 0, uncertain: 0, ambiguous: 0, uncovered: 0, new_intent: 0 };
        for (const c of mineAllPending) {
            if (c.triage) tc[c.triage] = (tc[c.triage] || 0) + 1;
            if (c.is_new_intent) tc.new_intent = (tc.new_intent || 0) + 1;
        }
        mineTriageCounts = tc;
        for (const k of Object.keys(tc)) $(`#tc-${k}`).text(tc[k] || 0);

        // Triage filter chips visible only on pending tab.
        $('#mine-triage-filter').toggle(mineCurrentStatus === 'pending');
        $('#mine-bulk-actions').toggle(mineCurrentStatus === 'pending' && tc.confident > 0);

        renderCoverageGapBanner();
        renderCandidates(filterByTriage(mineAllPending));
    } catch (e) {
        $('#mine-list').html(`<div class="empty-state">${escHtml(i18n.t('mine.failed_to_load'))}: ${escHtml(e.message || e)}</div>`);
    }
}

function filterByTriage(list) {
    if (!mineCurrentTriage) return list;
    if (mineCurrentTriage === 'new_intent') {
        return list.filter(c => c.is_new_intent);
    }
    return list.filter(c => c.triage === mineCurrentTriage);
}

function renderCoverageGapBanner() {
    // Only show when pending tab + any new_intent candidates exist.
    const newIntents = mineAllPending.filter(c => c.is_new_intent);
    const $banner = $('#mine-gap-banner');
    if (mineCurrentStatus !== 'pending' || newIntents.length === 0) {
        $banner.hide().empty();
        return;
    }
    // Top 3 by frequency (the most pressing coverage gaps).
    const top = newIntents
        .slice()
        .sort((a, b) => (b.frequency || 0) - (a.frequency || 0))
        .slice(0, 3);
    const items = top.map(c => {
        const sng = (c.llm_label && c.llm_label.suggested_new_resource) || {};
        return `<div class="mine-gap-item">
            <div class="mine-gap-item-head">
                <strong>${escHtml(c.rep_query)}</strong>
                <span class="mine-gap-freq">${escHtml(String(c.frequency || 0))}${escHtml(i18n.t('mine.window_freq_suffix'))}</span>
            </div>
            ${sng.what_it_should_do ? `<div class="mine-gap-spec">${escHtml(sng.what_it_should_do)}</div>` : ''}
            <div class="mine-gap-actions">
                <a class="btn btn-sm btn-ai" href="/resources.html?ai_draft_idea=${encodeURIComponent(sng.what_it_should_do || c.rep_query)}">${escHtml(i18n.t('mine.draft_new_resource'))}</a>
                <button class="btn btn-sm mine-reject" data-cid="${escAttr(c.id)}">${escHtml(i18n.t('mine.dismiss'))}</button>
            </div>
        </div>`;
    }).join('');
    $banner.show().html(`
        <div class="mine-gap-head">
            <span class="mine-gap-title">${escHtml(i18n.t('mine.coverage_gaps_title'))}</span>
            <span class="mine-gap-meta">${newIntents.length} ${escHtml(i18n.t('mine.coverage_gaps_count'))} — ${escHtml(i18n.tf('mine.coverage_top_shown', {n: top.length}))}</span>
        </div>
        <div class="mine-gap-list">${items}</div>
    `);
}

function renderCandidates(list) {
    const $box = $('#mine-list');
    if (!list.length) {
        const noKey = mineCurrentTriage ? 'mine.no_filtered'
            : (mineCurrentStatus === 'pending' ? 'mine.no_pending'
              : mineCurrentStatus === 'applied' ? 'mine.no_applied'
              : mineCurrentStatus === 'rejected' ? 'mine.no_rejected'
              : 'mine.no_stale');
        const hint = (mineCurrentStatus === 'pending' && !mineCurrentTriage)
            ? i18n.t('mine.run_to_scan') : '';
        // Use the unified onboarding empty state.
        const empty = (typeof renderEmptyState === 'function')
            ? renderEmptyState({
                icon: '⛏️',
                title: i18n.t(noKey),
                hint: hint,
            })
            : `<div class="empty-state">${escHtml(i18n.t(noKey))}${escHtml(hint ? ' ' + hint : '')}</div>`;
        $box.html(empty);
        return;
    }
    const resourceOptions = mineResources.map(r =>
        `<option value="${escAttr(r.id)}">${escHtml(r.name)}</option>`
    ).join('');
    const rows = list.map(c => renderRow(c, resourceOptions)).join('');
    $box.html(`<table class="mine-table">
        <thead><tr>
            <th class="col-freq">${escHtml(i18n.t('mine.col_freq'))}</th>
            <th class="col-triage">${escHtml(i18n.t('mine.col_triage'))}</th>
            <th>${escHtml(i18n.t('mine.col_query'))}</th>
            <th class="col-hint">${escHtml(i18n.t('mine.col_suggested'))}</th>
            <th class="col-meta">${escHtml(i18n.t('mine.col_last_seen'))}</th>
            <th class="col-actions">${escHtml(i18n.t('mine.col_action'))}</th>
        </tr></thead>
        <tbody>${rows}</tbody>
    </table>`);
}

function renderRow(c, resourceOptions) {
    const isPending = c.status === 'pending';
    const memberCount = (c.members || []).length;
    const memberHint = memberCount > 1
        ? `<span class="mine-members" title="${escAttr((c.members || []).join('\n'))}">${escHtml(i18n.tf('mine.paraphrase_count', {n: memberCount - 1}))}</span>`
        : '';

    // Triage badge — labels resolved at render time so they switch live.
    let triageBadge = '';
    if (c.triage) {
        const t = TRIAGE_BADGES[c.triage];
        const label = t ? i18n.t(t.key) : c.triage;
        const icon = t ? t.icon : '·';
        const cls = t ? t.cls : '';
        triageBadge = `<span class="mine-triage-badge mine-triage-${escHtml(cls)}" title="${escHtml(label)}">${icon} ${escHtml(label)}</span>`;
    }
    if (c.is_new_intent) {
        triageBadge += `<span class="mine-triage-badge mine-triage-newintent">✨ ${escHtml(i18n.t('mine.new_intent'))}</span>`;
    }

    // Suggested target (LLM > historical top-1).
    // The new-intent branch is built from i18n (already-escaped <em> wrap);
    // the existing-resource branch comes from arbitrary user data
    // (resource.name etc.) and MUST be escaped before HTML interpolation.
    const suggestedRid = c.suggested_resource_id || c.top1_resource_id || '';
    const suggestedName = c.is_new_intent
        ? `<em>${escHtml(i18n.t('mine.no_fit_new_resource'))}</em>`
        : escHtml(resourceNameById(suggestedRid) || c.top1_resource_name || suggestedRid || '');
    const sourceTag = c.llm_label && c.llm_label.target_resource_id
        ? `<span class="mine-source-tag mine-source-llm">${escHtml(i18n.t('mine.source_llm'))}</span>`
        : (c.triage === 'confident'
              ? `<span class="mine-source-tag mine-source-auto">${escHtml(i18n.t('mine.source_auto'))}</span>`
              : '');
    const scoreTag = c.top1_score_avg != null
        ? `<span class="mine-score">${escHtml(i18n.t('mine.avg'))} ${pctOrDash(c.top1_score_avg)}</span>`
        : '';

    // LLM reasoning row (only when LLM labelled it)
    const llmReasoning = (c.llm_label && c.llm_label.reasoning)
        ? `<div class="mine-llm-reasoning"><span class="mine-llm-conf">${escHtml(i18n.t('mine.confidence_label'))} ${(c.llm_label.confidence || 0).toFixed(2)}</span> ${escHtml(c.llm_label.reasoning)}</div>`
        : '';

    let actionsCell;
    if (isPending) {
        const preselectId = suggestedRid;
        let opts = `<option value="">${escHtml(i18n.t('mine.no_gt_option'))}</option>`;
        opts += resourceOptions;
        if (preselectId) {
            opts = opts.replace(`value="${escAttr(preselectId)}"`,
                                `value="${escAttr(preselectId)}" selected`);
        }
        actionsCell = `
            <select class="mine-resource-pick" data-cid="${escAttr(c.id)}">${opts}</select>
            <button class="btn btn-sm btn-primary mine-approve" data-cid="${escAttr(c.id)}">${escHtml(i18n.t('btn.approve'))}</button>
            <button class="btn btn-sm mine-reject" data-cid="${escAttr(c.id)}">${escHtml(i18n.t('btn.reject'))}</button>
        `;
    } else {
        const decided = c.decided_at ? fmtTimeShort(c.decided_at) : '';
        actionsCell = `<span class="mine-decided" title="${escHtml(decided)}">${escHtml(c.status)}${c.decision_resource_id ? ` → ${escHtml(resourceNameById(c.decision_resource_id) || c.decision_resource_id)}` : ''}</span>`;
    }

    return `<tr data-cid="${escAttr(c.id)}">
        <td class="col-freq mine-freq">${escHtml(String(c.frequency || 0))}</td>
        <td class="col-triage">${triageBadge}</td>
        <td>
            <div class="mine-rep">${escHtml(c.rep_query || '')}</div>
            ${memberHint}
            ${llmReasoning}
        </td>
        <td class="col-hint">
            ${suggestedName ? `<div class="mine-top1">${suggestedName} ${sourceTag}</div>${scoreTag}` : '<span class="form-kq-hint">—</span>'}
        </td>
        <td class="col-meta" title="${escAttr(fmtTimeShort(c.last_seen))}">${escHtml(relativeTime(c.last_seen))}</td>
        <td class="col-actions">${actionsCell}</td>
    </tr>`;
}

function resourceNameById(rid) {
    const r = mineResources.find(x => x.id === rid);
    return r ? r.name : '';
}

async function approveCandidate(cid, rid) {
    try {
        const resp = await API.request('POST', '/api/mine/approve', { candidate_id: cid, resource_id: rid });
        showToast(resp.detail || i18n.t('mine.applied_msg'), 'success');
        await loadCandidates();
    } catch (e) {
        showToast(e.message || String(e), 'error');
    }
}

async function rejectCandidate(cid) {
    try {
        await API.request('POST', '/api/mine/reject', { candidate_id: cid });
        showToast(i18n.t('mine.rejected_msg'), 'info');
        await loadCandidates();
    } catch (e) {
        showToast(e.message || String(e), 'error');
    }
}

async function approveAllConfident() {
    const ids = mineAllPending
        .filter(c => c.triage === 'confident' && c.suggested_resource_id)
        .map(c => c.id);
    if (!ids.length) {
        showToast(i18n.t('mine.no_confident_to_approve'), 'info');
        return;
    }
    if (!await showConfirm(i18n.tf('mine.confirm_approve_all_confident', {n: ids.length}))) {
        return;
    }
    const $btn = $('#btn-mine-approve-confident').prop('disabled', true).text(i18n.t('mine.applying'));
    try {
        const resp = await API.request('POST', '/api/mine/batch_approve', { candidate_ids: ids, use_suggested: true });
        const a = (resp.applied || []).length;
        const s = (resp.skipped || []).length;
        const rest = s ? i18n.tf('mine.applied_skipped_with', {s}) : '';
        showToast(i18n.tf('mine.applied_skipped', {a, rest}), a ? 'success' : 'warning');
        await loadCandidates();
    } catch (e) {
        showToast(e.message || String(e), 'error');
    } finally {
        $btn.prop('disabled', false).text(i18n.t('mine.approve_confident'));
    }
}

$(function () {
    waitForPool().then(async () => {
        if (!getPoolId()) return;
        await loadResourceList();
        await loadCandidates();
    });
    onPoolChange(async () => {
        await loadResourceList();
        await loadCandidates();
    });
    // Re-render dynamic UI on language change so live-loaded tables /
    // banners / drift card switch language without needing a refresh.
    document.addEventListener('oxysourcing:lang-change', function () {
        renderCoverageGapBanner();
        renderCandidates(filterByTriage(mineAllPending));
    });

    $('#btn-mine-run').on('click', runMining);
    $('#btn-mine-refresh').on('click', loadCandidates);
    $('#btn-mine-approve-confident').on('click', approveAllConfident);

    $('#mine-tabs').on('click', '.mine-tab', function () {
        const st = $(this).data('status');
        if (st === mineCurrentStatus) return;
        mineCurrentStatus = st;
        mineCurrentTriage = '';
        $('.mine-tab').removeClass('active');
        $(this).addClass('active');
        $('.mine-triage-chip').removeClass('active').filter('[data-triage=""]').addClass('active');
        loadCandidates();
    });

    $('#mine-triage-filter').on('click', '.mine-triage-chip', function () {
        const t = $(this).data('triage') || '';
        if (t === mineCurrentTriage) return;
        mineCurrentTriage = t;
        $('.mine-triage-chip').removeClass('active');
        $(this).addClass('active');
        renderCandidates(filterByTriage(mineAllPending));
    });

    $('#mine-list').on('click', '.mine-approve', function () {
        const cid = $(this).data('cid');
        const rid = $(this).closest('tr').find('.mine-resource-pick').val() || '';
        approveCandidate(cid, rid);
    });
    $('#mine-list').on('click', '.mine-reject', function () {
        rejectCandidate($(this).data('cid'));
    });
    // Coverage banner reuses .mine-reject to dismiss new-intent candidates.
    $('#mine-gap-banner').on('click', '.mine-reject', function () {
        rejectCandidate($(this).data('cid'));
    });

    // ===== M5: drift detection =====
    $('#btn-mine-drift').on('click', runDriftCheck);
});

async function runDriftCheck() {
    const $btn = $('#btn-mine-drift').prop('disabled', true).text(i18n.t('mine.checking_drift'));
    const $card = $('#mine-drift-card');
    const window_days = parseInt($('#mine-window-days').val(), 10) || 7;
    const limit = parseInt($('#mine-limit').val(), 10) || 5000;
    const cluster_threshold = parseFloat($('#mine-cluster-threshold').val()) || 0.92;
    try {
        const data = await API.request('GET',
            `/api/mine/drift?window_days=${window_days}&limit=${limit}&cluster_threshold=${cluster_threshold}&match_threshold=0.88`);
        renderDrift(data);
    } catch (e) {
        $card.show().html(`<div class="ai-status-err ai-draft-status" style="display:block;">${escHtml(e.message || String(e))}</div>`);
    } finally {
        $btn.prop('disabled', false).text(i18n.t('mine.check_drift'));
    }
}

function renderDrift(data) {
    const $card = $('#mine-drift-card');
    const wcov = data.weighted_coverage;
    const ucov = data.coverage;
    const cls = wcov == null ? 'm5-warn'
        : (wcov >= 0.7 ? 'm5-good' : (wcov >= 0.4 ? 'm5-warn' : 'm5-bad'));
    const wcovTxt = wcov == null ? '—' : (wcov * 100).toFixed(1) + '%';
    const ucovTxt = ucov == null ? '—' : (ucov * 100).toFixed(1) + '%';
    const advice = wcov == null
        ? i18n.t('mine.drift_advice_no_data')
        : (wcov >= 0.7 ? i18n.t('mine.drift_advice_low')
          : wcov >= 0.4 ? i18n.t('mine.drift_advice_partial')
          : i18n.t('mine.drift_advice_high'));

    const gaps = (data.gap_clusters || []).slice(0, 8).map(g => `
        <li>
            <span class="mine-drift-freq">${escHtml(String(g.frequency))}×</span>
            <span class="mine-drift-q">${escHtml(g.rep_query)}</span>
            ${g.best_test_query
                ? `<span class="form-kq-hint">${escHtml(i18n.t('mine.drift_closest_test'))}: ${escHtml(g.best_test_query)} (${(g.best_test_sim * 100).toFixed(0)}%)</span>`
                : `<span class="form-kq-hint">${escHtml(i18n.t('mine.drift_no_match'))}</span>`}
        </li>
    `).join('');
    const dead = (data.dead_test_queries || []).slice(0, 8).map(d => `
        <li>
            <span class="mine-drift-q">${escHtml(d.test_query)}</span>
            ${d.best_prod_query
                ? `<span class="form-kq-hint">${escHtml(i18n.t('mine.drift_closest_prod'))}: ${escHtml(d.best_prod_query)} (${(d.best_prod_sim * 100).toFixed(0)}%)</span>`
                : `<span class="form-kq-hint">${escHtml(i18n.t('mine.drift_no_prod'))}</span>`}
        </li>
    `).join('');

    $card.show().html(`
        <div class="mine-drift-head">
            <span class="mine-drift-title">${escHtml(i18n.t('mine.drift_title'))}</span>
            <span class="form-kq-hint">${data.production_clusters} ${escHtml(i18n.t('mine.drift_prod_clusters'))} · ${data.test_queries} ${escHtml(i18n.t('mine.drift_test_queries'))} · ${escHtml(i18n.t('mine.drift_window'))} ${data.window_days}${escHtml(i18n.t('mine.drift_days'))}</span>
        </div>
        <div class="mine-drift-metrics">
            <div class="m5-card ${cls}">
                <div class="m5-card-label">${escHtml(i18n.t('mine.drift_weighted_coverage'))}</div>
                <div class="m5-card-val">${wcovTxt}</div>
                <div class="m5-card-sub">${escHtml(i18n.tf('mine.drift_clusters_matched', {m: data.matched_clusters, t: data.production_clusters}))} · ${escHtml(i18n.t('mine.drift_unweighted'))} ${ucovTxt}</div>
            </div>
            <div class="m5-card">
                <div class="m5-card-label">${escHtml(i18n.t('mine.drift_prod_gaps'))}</div>
                <div class="m5-card-val">${(data.gap_clusters || []).length}</div>
                <div class="m5-card-sub">${escHtml(i18n.t('mine.drift_prod_gaps_sub'))}</div>
            </div>
            <div class="m5-card">
                <div class="m5-card-label">${escHtml(i18n.t('mine.drift_dead_test'))}</div>
                <div class="m5-card-val">${(data.dead_test_queries || []).length}</div>
                <div class="m5-card-sub">${escHtml(i18n.t('mine.drift_dead_test_sub'))}</div>
            </div>
        </div>
        <div class="mine-drift-advice">${escHtml(advice)}</div>
        ${gaps ? `<div class="mine-drift-section">
            <div class="mine-drift-subhead">${escHtml(i18n.t('mine.drift_top_gaps'))}</div>
            <ul class="mine-drift-list">${gaps}</ul>
            <div class="form-kq-hint">${escHtml(i18n.t('mine.drift_top_gaps_tip'))}</div>
        </div>` : ''}
        ${dead ? `<div class="mine-drift-section">
            <div class="mine-drift-subhead">${escHtml(i18n.t('mine.drift_dead_test'))}</div>
            <ul class="mine-drift-list">${dead}</ul>
            <div class="form-kq-hint">${escHtml(i18n.t('mine.drift_dead_tip'))}</div>
        </div>` : ''}
    `);
}
