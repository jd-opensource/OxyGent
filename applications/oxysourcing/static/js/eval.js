let evalData = null;
let currentTab = 'failed';
let evalHistory = [];
let currentEvalId = null;
let compareMode = false;
let compareSelection = []; // ids in selection order, max 2

async function runEval() {
    const $btn = $('#btn-run-eval');
    if ($btn.prop('disabled')) return;  // already running — guard against double-click
    const topN = parseInt($('#eval-topn').val()) || 5;
    const note = $('#eval-note').val().trim();
    // Pre-check: a pool with zero test_queries makes Eval meaningless and
    // produces an all-zero / confusing result. Block early with a clear
    // empty-state pointing the user to where test queries get added.
    let testQueryCount = null;
    try {
        const pid = getPoolId();
        if (pid) {
            const stats = await API.getPoolStats(pid);
            if ((stats.test_query_count || 0) === 0) {
                showEvalEmptyState();
                return;
            }
            testQueryCount = stats.test_query_count;
        }
    } catch (_) { /* if stats fail, fall through and let the API error speak. */ }
    const $loading = $('#eval-loading');
    // Replace the static "Running..." with a count-aware hint so the user
    // has a sense of how long this will take. Eval doesn't
    // currently emit progress events, so we can't show a percentage; the
    // count is the next-best signal.
    if (testQueryCount && testQueryCount > 0) {
        const tpl = (window.i18n && window.i18n.tf)
            ? window.i18n.tf('eval.running_with_count', { n: testQueryCount.toLocaleString() })
            : null;
        $loading.text(tpl || `Running eval over ${testQueryCount.toLocaleString()} test queries…`);
    } else {
        $loading.text(window.i18n ? window.i18n.t('generic.running') : 'Running...');
    }
    $loading.show();
    // Disable the trigger + swap its label so the busy state is obvious
    // even if the user looks away from #eval-loading.
    const origLabel = $btn.text();
    $btn.prop('disabled', true)
        .text(window.i18n ? window.i18n.t('generic.running') : 'Running...');
    try {
        evalData = await API.runEval(topN, note);
        renderMetrics();
        renderCases();
        $('#eval-empty').hide();
        $('#eval-metrics, #eval-tabs').show();
        $('#eval-compare').hide();
        $('#eval-note').val('');
        // Auto-link to the just-saved history entry so the Breakdown /
        // Cluster tabs can resolve the right eval id without a click.
        // The save happens server-side inside /api/eval, so the newest
        // history row is ours.
        await loadHistory();
        if (evalHistory && evalHistory.length) {
            currentEvalId = evalHistory[evalHistory.length - 1].id;
        }
        checkRegression();
    } catch (e) {
        showToast(e.message, 'error');
    } finally {
        $('#eval-loading').hide();
        $btn.prop('disabled', false).text(origLabel);
    }
}

function showEvalEmptyState() {
    // Reusable banner shown both when the pool has 0 test queries at click
    // time AND on page load (if the user hasn't run anything yet but the
    // pool is empty). i18n keys live in i18n.js → eval.empty_no_test_*.
    let $empty = $('#eval-empty');
    if (!$empty.length) {
        $empty = $(`
            <div class="empty-state-onboarding" id="eval-empty">
                <div class="empty-state-icon">📋</div>
                <div class="empty-state-title" data-i18n="eval.empty_no_test_title">No test queries to evaluate</div>
                <div class="empty-state-hint" data-i18n="eval.empty_no_test_hint">Eval measures recall@N against held-out test queries. This pool doesn't have any yet — add some on a resource (Detail mode → Test Queries panel) or mine them from production traffic.</div>
                <div class="empty-state-actions">
                    <a class="btn btn-sm btn-primary" href="/resources.html?view=detail" data-i18n="eval.empty_open_resources">Open Resources →</a>
                    <a class="btn btn-sm" href="/mine.html" data-i18n="eval.empty_open_mine">Mine from traffic</a>
                </div>
            </div>
        `);
        $('.eval-main').find('.eval-controls').closest('.page-header').after($empty);
        if (window.i18n && window.i18n.apply) window.i18n.apply();
    }
    $('#eval-metrics, #eval-tabs, #eval-results, #eval-compare, #eval-m5-metrics').hide();
    $empty.show();
}

async function loadHistory() {
    try {
        evalHistory = await API.getEvalHistory(100);
        renderHistory();
    } catch (e) {
        console.error(e);
    }
}

function fmtTimeLocal(iso) { return fmtTime(iso); }  // use common.js helper

function renderHistory() {
    const $list = $('#eval-history-list');
    if (!evalHistory.length) {
        $list.html('<div class="eval-history-empty">No eval runs yet</div>');
        return;
    }
    const html = evalHistory.slice().reverse().map(h => {
        const isActive = h.id === currentEvalId;
        const isSel = compareSelection.includes(h.id);
        return `<div class="eval-history-item ${isActive ? 'active' : ''} ${isSel ? 'compare-selected' : ''}" data-id="${h.id}">
            <div class="eval-history-row">
                <input type="checkbox" class="eval-history-cb" data-id="${h.id}" ${isSel ? 'checked' : ''} title="Pick to compare">
                <span class="eval-history-recall">R@${h.top_n} ${(h.recall_at_n * 100).toFixed(1)}%</span>
                <span class="eval-history-mrr">MRR ${h.mrr_at_n.toFixed(3)}</span>
                <button class="eval-history-del" data-id="${h.id}" title="Delete">&times;</button>
            </div>
            <div class="eval-history-time" title="${escHtml(fmtTime(h.timestamp))}">${escHtml(relativeTime(h.timestamp))} · ${h.total_queries}q</div>
            ${h.note ? `<div class="eval-history-note">${escHtml(h.note)}</div>` : ''}
        </div>`;
    }).join('');
    $list.html(html);
}

function renderMetrics() {
    $('#m-recall').text((evalData.recall_at_n * 100).toFixed(1) + '%');
    $('#m-mrr').text(evalData.mrr_at_n.toFixed(3));
    $('#m-total').text(evalData.total_queries);
    $('#m-pass').text(evalData.passed_cases.length);
    $('#m-fail').text(evalData.failed_cases.length);
    // M5: render weighted + FP-rate side-panel. Hidden when no weights/negs exist.
    renderM5Metrics();
    // Reveal the Negative tab only when there are negatives.
    const negCount = (evalData.negative_cases || []).length;
    $('.eval-tab-negative').toggle(negCount > 0);
    $('#eval-tab-neg-count').text(negCount || 0);
}

function renderM5Metrics() {
    const $box = $('#eval-m5-metrics');
    if (!$box.length) return;
    const wr = evalData.weighted_recall_at_n;
    const wmrr = evalData.weighted_mrr_at_n;
    const tw = evalData.total_weighted;
    const fpRate = evalData.fp_rate;
    const wFp = evalData.weighted_fp_rate;
    const negCount = (evalData.negative_cases || []).length;
    const fpThr = evalData.fp_threshold;

    const haveWeights = tw != null && tw > evalData.total_queries;
    const haveNegs = negCount > 0;
    if (!haveWeights && !haveNegs) {
        $box.hide().empty();
        return;
    }
    const items = [];
    if (haveWeights) {
        items.push(`
            <div class="m5-card" title="Each test query contributes its production frequency, not 1. High = the queries you actually pass also dominate real traffic.">
                <div class="m5-card-label">Weighted Recall@N <span class="m5-tag">freq-weighted</span></div>
                <div class="m5-card-val">${(wr * 100).toFixed(1)}%</div>
                <div class="m5-card-sub">Total weight: ${tw}</div>
            </div>
            <div class="m5-card" title="Frequency-weighted MRR">
                <div class="m5-card-label">Weighted MRR@N</div>
                <div class="m5-card-val">${wmrr.toFixed(3)}</div>
            </div>
        `);
    }
    if (haveNegs) {
        const fpClass = fpRate == null ? '' : (fpRate <= 0.05 ? 'm5-good' : (fpRate <= 0.2 ? 'm5-warn' : 'm5-bad'));
        items.push(`
            <div class="m5-card ${fpClass}" title="Fraction of negative test queries (queries the user marked as 'no resource matches') that the system would still confidently route. Lower = better.">
                <div class="m5-card-label">False-Positive Rate <span class="m5-tag">vs ${negCount} neg</span></div>
                <div class="m5-card-val">${fpRate == null ? '—' : (fpRate * 100).toFixed(1) + '%'}</div>
                <div class="m5-card-sub">@ score ≥ ${fpThr != null ? fpThr.toFixed(2) : '—'}${wFp != null ? ` · weighted ${(wFp * 100).toFixed(1)}%` : ''}</div>
            </div>
        `);
    }
    $box.show().html(items.join(''));
}

function renderCases() {
    const $container = $('#eval-results');
    if (currentTab === 'negative') {
        renderNegativeCases();
        return;
    }
    if (currentTab === 'breakdown') {
        renderBreakdownTab();
        return;
    }
    if (currentTab === 'clusters') {
        renderClustersTab();
        return;
    }
    const cases = currentTab === 'failed' ? evalData.failed_cases : evalData.passed_cases;

    if (!cases.length) {
        const key = currentTab === 'failed' ? 'eval.no_failed_cases' : 'eval.no_passed_cases';
        $container.html(`<div class="empty-state">${escHtml(i18n.t(key))}</div>`);
        return;
    }

    $container.html(cases.map((c, idx) => `
        <div class="eval-case ${c.hit ? 'eval-case-pass' : 'eval-case-fail'}" data-idx="${idx}">
            <div class="eval-case-header">
                <span class="eval-case-status">${c.hit ? escHtml(i18n.tf('eval.case_pass_rank', {n: c.rank})) : escHtml(i18n.t('eval.case_miss'))}</span>
                <span class="eval-case-query">"${escHtml(c.test_query)}"</span>
                ${c.weight && c.weight > 1 ? `<span class="eval-case-weight" title="Production frequency for this query">×${c.weight}</span>` : ''}
                ${!c.hit ? `<div class="eval-case-quick-actions">
                    <button class="btn btn-sm btn-eval-why" data-idx="${idx}">${escHtml(i18n.t('eval.why_btn'))}</button>
                    <button class="btn btn-sm btn-ai btn-eval-ai-diagnose" data-idx="${idx}">${escHtml(i18n.t('eval.ai_diagnose_btn'))}</button>
                    <a class="btn btn-sm btn-eval-replay" href="/recall.html?q=${encodeURIComponent(c.test_query)}" target="_blank">${escHtml(i18n.t('eval.replay_recall'))}</a>
                </div>` : ''}
            </div>
            <div class="eval-case-expected">
                <span class="eval-label">${escHtml(i18n.t('eval.expected'))}</span> ${c.resource_descriptors.map(k => `<span class="tag">${escHtml(k)}</span>`).join(' ')}
            </div>
            <div class="eval-case-actual">
                <span class="eval-label">${escHtml(i18n.tf('eval.top_n_label', {n: evalData.top_n}))}</span>
                ${c.top_results.map((r, i) => `
                    <div class="eval-result-row ${r.resource.id === c.resource_id ? 'eval-result-hit' : ''}">
                        <span class="eval-rank">#${i+1}</span>
                        <span class="eval-result-score">${(r.score * 100).toFixed(1)}%</span>
                        <span class="eval-result-key">${escHtml(r.resource.descriptors[0])}</span>
                        <span class="eval-result-matched">← ${escHtml(r.matched_descriptor)}</span>
                    </div>
                `).join('')}
            </div>
            <div class="eval-why-panel" data-idx="${idx}" style="display:none;"></div>
            ${!c.hit ? `<div class="eval-case-actions recall-add-query">
                <span class="recall-add-label">${escHtml(i18n.t('eval.add_to_resource'))}</span>
                ${renderAddToButtons(c.resource_id, c.test_query)}
            </div>` : ''}
        </div>
    `).join(''));
}

function renderNegativeCases() {
    const $container = $('#eval-results');
    const negs = evalData.negative_cases || [];
    const fpThr = evalData.fp_threshold;
    if (!negs.length) {
        $container.html(`<div class="empty-state">${escHtml(i18n.t('eval.no_negative_cases'))}</div>`);
        return;
    }
    const sorted = negs.slice().sort((a, b) => {
        if (a.is_false_positive !== b.is_false_positive) return a.is_false_positive ? -1 : 1;
        return (b.top1_score || 0) - (a.top1_score || 0);
    });
    const thrTxt = fpThr != null ? fpThr.toFixed(2) : '0.65';
    $container.html(`
        <div class="eval-neg-help">
            ${escHtml(i18n.t('eval.neg_help'))} <strong>${escHtml(i18n.t('eval.neg_help_strong_no'))}</strong> ${escHtml(i18n.t('eval.neg_help_tail'))} <code>${thrTxt}</code> ${escHtml(i18n.t('eval.neg_help_tail2'))} <strong>${escHtml(i18n.t('eval.neg_help_strong_fp'))}</strong> ${escHtml(i18n.t('eval.neg_help_tail3'))}
        </div>
        ${sorted.map(c => {
            const score = c.top1_score == null ? '—' : (c.top1_score * 100).toFixed(1) + '%';
            const cls = c.is_false_positive ? 'eval-neg-fp' : 'eval-neg-ok';
            const verdict = c.is_false_positive ? i18n.t('eval.neg_fp') : i18n.t('eval.neg_ok');
            return `
                <div class="eval-case ${cls}">
                    <div class="eval-case-header">
                        <span class="eval-case-status">${escHtml(verdict)}</span>
                        <span class="eval-case-query">"${escHtml(c.test_query)}"</span>
                        ${c.weight && c.weight > 1 ? `<span class="eval-case-weight">×${c.weight}</span>` : ''}
                    </div>
                    <div class="eval-case-actual">
                        <span class="eval-label">${escHtml(i18n.t('eval.top1_label'))}</span>
                        <span class="eval-result-score">${score}</span>
                        ${c.top1_resource_name ? `<span class="eval-result-key">${escHtml(c.top1_resource_name)}</span>` : `<span class="form-kq-hint">${escHtml(i18n.t('eval.no_result'))}</span>`}
                    </div>
                </div>
            `;
        }).join('')}
    `);
}

// Render the structured LLM diagnosis returned by /api/ai/diagnose_failure
// as a panel with one-click "Apply" buttons for each suggested patch.
// Each Apply button serializes its action object into data-action so the
// click handler can fire it through /api/ai/apply_patch.
function renderAiDiagnosis(diag, c) {
    const verdictBadge = diag.verdict
        ? `<span class="ai-diag-verdict ai-diag-verdict-${escHtml(String(diag.verdict).split('_')[0])}">${escHtml(diag.verdict)}</span>`
        : '';
    const conf = (diag.confidence || 0).toFixed(2);
    const summary = diag.summary || '';
    const root = diag.root_cause || '';
    const p = diag.patches || {};
    const adds = p.add_descriptors_to_expected || [];
    const removes = p.remove_descriptors_from_intercepting || [];
    const promote = !!p.promote_test_query;
    const expectedRid = p.expected_resource_id || c.resource_id;
    const expectedName = p.expected_resource_name || '';

    const addRows = adds.map(d => {
        const action = JSON.stringify({ type: 'add_descriptors', resource_id: expectedRid, descriptors: [d] }).replace(/'/g, '&#39;');
        return `<div class="ai-patch-row">
            <span class="ai-patch-icon ai-patch-add">+</span>
            <span class="ai-patch-text">${escHtml(d)}</span>
            <span class="ai-patch-target">→ ${escHtml(expectedName)}</span>
            <button class="btn btn-sm btn-primary btn-ai-apply" data-action='${action}'>${escHtml(i18n.t('eval.ai_apply'))}</button>
        </div>`;
    }).join('');

    const removeRows = removes.map(r => {
        const action = JSON.stringify({ type: 'remove_descriptor', resource_id: r.resource_id, descriptor: r.descriptor }).replace(/'/g, '&#39;');
        return `<div class="ai-patch-row">
            <span class="ai-patch-icon ai-patch-remove">−</span>
            <span class="ai-patch-text">${escHtml(r.descriptor)}</span>
            <span class="ai-patch-target" title="${escHtml(r.reason || '')}">↓ ${escHtml(r.resource_name || r.resource_id)}</span>
            <button class="btn btn-sm btn-danger btn-ai-apply" data-action='${action}'>${escHtml(i18n.t('eval.ai_apply'))}</button>
        </div>`;
    }).join('');

    const promoteRow = promote ? (() => {
        const action = JSON.stringify({ type: 'promote_test_query', resource_id: expectedRid, text: p.promote_test_query_text || c.test_query }).replace(/'/g, '&#39;');
        return `<div class="ai-patch-row">
            <span class="ai-patch-icon ai-patch-promote">↑</span>
            <span class="ai-patch-text">"${escHtml(c.test_query)}"</span>
            <span class="ai-patch-target">→ descriptor on ${escHtml(expectedName)}</span>
            <button class="btn btn-sm btn-primary btn-ai-apply" data-action='${action}'>${escHtml(i18n.t('eval.ai_apply'))}</button>
        </div>`;
    })() : '';

    const totalPatches = adds.length + removes.length + (promote ? 1 : 0);
    const applyAll = totalPatches > 1
        ? `<button class="btn btn-sm btn-ai btn-ai-apply-all">${escHtml(i18n.tf('eval.ai_apply_all', {n: totalPatches}))}</button>`
        : '';
    const noPatches = totalPatches === 0
        ? `<div class="ai-patch-empty">${escHtml(i18n.t('eval.ai_no_patches'))}</div>`
        : '';

    return `
        <div class="ai-diag-panel">
            <div class="ai-diag-head">
                <span class="ai-diag-tag">${escHtml(i18n.t('eval.ai_diag_label'))}</span>
                ${verdictBadge}
                <span class="ai-diag-conf">${escHtml(i18n.t('mine.confidence_label'))} ${conf}</span>
                <span class="ai-diag-spacer"></span>
                ${applyAll}
            </div>
            ${root ? `<div class="ai-diag-root"><strong>${escHtml(i18n.t('eval.ai_root_cause'))}</strong> ${escHtml(root)}</div>` : ''}
            ${summary ? `<div class="ai-diag-summary">${escHtml(summary)}</div>` : ''}
            <div class="ai-diag-patches">
                ${addRows}
                ${removeRows}
                ${promoteRow}
                ${noPatches}
            </div>
        </div>
    `;
}

function diagnoseFailedCase(c) {
    const stolenBy = (c.top_results || []).find(r => r.resource.id !== c.resource_id);
    const ownInTop = (c.top_results || []).find(r => r.resource.id === c.resource_id);
    const topN = (c.top_results || []).length;

    const fmtPct = v => (v * 100).toFixed(1) + '%';

    let verdict = '';
    if (!stolenBy && !ownInTop) {
        verdict = i18n.tf('eval.diag_below_threshold', { n: topN });
    } else if (stolenBy) {
        const ownNote = ownInTop
            ? i18n.tf('eval.diag_own_rank_note', {
                rank: c.top_results.findIndex(r => r.resource.id === c.resource_id) + 1,
                score: fmtPct(ownInTop.score),
            })
            : '';
        verdict = i18n.tf('eval.diag_intercepted_full', {
            name: escHtml(stolenBy.resource.name),
            score: fmtPct(stolenBy.score),
            desc: escHtml(stolenBy.matched_descriptor),
            ownNote,
        });
    } else if (ownInTop) {
        verdict = i18n.tf('eval.diag_own_too_low_full', {
            n: topN,
            desc: escHtml(ownInTop.matched_descriptor),
            score: fmtPct(ownInTop.score),
        });
    }

    return `
        <div class="eval-why-verdict">
            <strong>${escHtml(i18n.t('eval.diag_diagnosis'))}</strong> ${verdict}
        </div>
    `;
}

function showHistoryEntry(id) {
    const h = evalHistory.find(e => e.id === id);
    if (!h) return;
    currentEvalId = id;
    evalData = {
        top_n: h.top_n,
        total_queries: h.total_queries,
        recall_at_n: h.recall_at_n,
        mrr_at_n: h.mrr_at_n,
        passed_cases: h.passed_cases || [],
        failed_cases: h.failed_cases || [],
        // M5 fields — may be missing on old history entries.
        weighted_recall_at_n: h.weighted_recall_at_n != null ? h.weighted_recall_at_n : h.recall_at_n,
        weighted_mrr_at_n: h.weighted_mrr_at_n != null ? h.weighted_mrr_at_n : h.mrr_at_n,
        total_weighted: h.total_weighted,
        negative_cases: h.negative_cases || [],
        fp_threshold: h.fp_threshold,
        fp_rate: h.fp_rate,
        weighted_fp_rate: h.weighted_fp_rate,
    };
    renderMetrics();
    renderCases();
    $('#eval-metrics, #eval-tabs').show();
    $('#eval-compare').hide();
    renderHistory();
}

function renderCompareView() {
    if (compareSelection.length !== 2) return;
    const [aId, bId] = compareSelection;
    const a = evalHistory.find(e => e.id === aId);
    const b = evalHistory.find(e => e.id === bId);
    if (!a || !b) return;

    const arrow = (av, bv) => bv > av ? '<span style="color:#66bb6a;">↑</span>' : (bv < av ? '<span style="color:#ef5350;">↓</span>' : '=');
    const diff = (av, bv) => {
        const d = bv - av;
        const cls = d > 0 ? 'color:#66bb6a;' : (d < 0 ? 'color:#ef5350;' : '');
        const sign = d > 0 ? '+' : '';
        return `<span style="${cls}">${sign}${(d * 100).toFixed(2)}%</span>`;
    };

    const idsA = new Set((a.failed_cases || []).map(c => c.resource_id + '|' + c.test_query));
    const idsB = new Set((b.failed_cases || []).map(c => c.resource_id + '|' + c.test_query));
    const newlyFailed = [...idsB].filter(x => !idsA.has(x));
    const newlyPassed = [...idsA].filter(x => !idsB.has(x));

    $('#eval-metrics, #eval-tabs, #eval-results').hide();
    $('#eval-compare').show().html(`
        <div class="eval-compare-header">
            <h3>${escHtml(i18n.t('eval.compare_a_vs_b'))}</h3>
            <button class="btn btn-sm" id="btn-exit-compare">${escHtml(i18n.t('eval.exit_compare'))}</button>
        </div>
        <div class="eval-compare-runs">
            <div class="eval-compare-run">
                <div class="eval-compare-label">A · ${fmtTime(a.timestamp)}</div>
                ${a.note ? `<div class="eval-compare-note">${escHtml(a.note)}</div>` : ''}
            </div>
            <div class="eval-compare-run">
                <div class="eval-compare-label">B · ${fmtTime(b.timestamp)}</div>
                ${b.note ? `<div class="eval-compare-note">${escHtml(b.note)}</div>` : ''}
            </div>
        </div>
        <table class="eval-compare-table">
            <thead><tr><th>${escHtml(i18n.t('eval.compare_col_metric'))}</th><th>A</th><th>B</th><th>Δ</th></tr></thead>
            <tbody>
                <tr><td>Recall@${a.top_n}</td><td>${(a.recall_at_n * 100).toFixed(2)}%</td><td>${(b.recall_at_n * 100).toFixed(2)}% ${arrow(a.recall_at_n, b.recall_at_n)}</td><td>${diff(a.recall_at_n, b.recall_at_n)}</td></tr>
                <tr><td>MRR@${a.top_n}</td><td>${a.mrr_at_n.toFixed(4)}</td><td>${b.mrr_at_n.toFixed(4)} ${arrow(a.mrr_at_n, b.mrr_at_n)}</td><td>${diff(a.mrr_at_n, b.mrr_at_n)}</td></tr>
                <tr><td>${escHtml(i18n.t('eval.compare_col_passed'))}</td><td>${a.passed_count}</td><td>${b.passed_count}</td><td>${b.passed_count - a.passed_count > 0 ? '+' : ''}${b.passed_count - a.passed_count}</td></tr>
                <tr><td>${escHtml(i18n.t('eval.compare_col_failed'))}</td><td>${a.failed_count}</td><td>${b.failed_count}</td><td>${b.failed_count - a.failed_count > 0 ? '+' : ''}${b.failed_count - a.failed_count}</td></tr>
                <tr><td>${escHtml(i18n.t('eval.compare_col_total_queries'))}</td><td>${a.total_queries}</td><td>${b.total_queries}</td><td>${b.total_queries - a.total_queries > 0 ? '+' : ''}${b.total_queries - a.total_queries}</td></tr>
            </tbody>
        </table>
        <div class="eval-compare-changes">
            <div class="eval-compare-change-col">
                <h4 style="color:#ef5350;">${escHtml(i18n.tf('eval.newly_failed', {n: newlyFailed.length}))}</h4>
                ${newlyFailed.length ? newlyFailed.slice(0, 30).map(x => {
                    const parts = x.split('|');
                    return `<div class="eval-compare-case">"${escHtml(parts[1])}"</div>`;
                }).join('') : `<div style="color:var(--text-secondary);font-size:12px;">${escHtml(i18n.t('eval.compare_none'))}</div>`}
            </div>
            <div class="eval-compare-change-col">
                <h4 style="color:#66bb6a;">${escHtml(i18n.tf('eval.newly_passed', {n: newlyPassed.length}))}</h4>
                ${newlyPassed.length ? newlyPassed.slice(0, 30).map(x => {
                    const parts = x.split('|');
                    return `<div class="eval-compare-case">"${escHtml(parts[1])}"</div>`;
                }).join('') : `<div style="color:var(--text-secondary);font-size:12px;">${escHtml(i18n.t('eval.compare_none'))}</div>`}
            </div>
        </div>
    `);
}

function exitCompareMode() {
    compareMode = false;
    compareSelection = [];
    $('#btn-eval-compare-toggle').removeClass('active');
    $('#eval-compare-hint').hide();
    $('#eval-compare').hide();
    if (evalData) {
        $('#eval-metrics, #eval-tabs').show();
        renderCases();
    }
    renderHistory();
}

$(function () {
    waitForPool().then(() => { if (getPoolId()) loadHistory(); });

    onPoolChange(() => {
        currentEvalId = null;
        compareSelection = [];
        evalData = null;
        $('#eval-metrics, #eval-tabs').hide();
        $('#eval-compare').hide();
        $('#eval-results').empty();
        loadHistory();
    });

    // Re-render dynamic UI on language change.
    document.addEventListener('oxysourcing:lang-change', function () {
        if (evalData) renderCases();
        loadHistory();
        loadPatchTray();
    });

    // Checkbox-based compare: select 2 → auto enter compare mode
    $('#eval-history-list').on('change', '.eval-history-cb', function (e) {
        e.stopPropagation();
        const id = $(this).data('id');
        const i = compareSelection.indexOf(id);
        if ($(this).is(':checked')) {
            if (i < 0) compareSelection.push(id);
            if (compareSelection.length > 2) {
                // Remove oldest
                const dropped = compareSelection.shift();
                $(`.eval-history-cb[data-id="${dropped}"]`).prop('checked', false);
            }
        } else {
            if (i >= 0) compareSelection.splice(i, 1);
        }
        renderHistory();
        if (compareSelection.length === 2) {
            renderCompareView();
        } else if (compareSelection.length < 2 && $('#eval-compare').is(':visible')) {
            // Drop out of compare view back to whichever entry was last shown
            $('#eval-compare').hide();
            if (evalData) { $('#eval-metrics, #eval-tabs').show(); renderCases(); }
        }
    });

    $('#btn-run-eval').on('click', runEval);

    $('#eval-topn').on('input', function () {
        $('#eval-topn-value').text($(this).val());
    });

    $('#eval-tabs').on('click', '.eval-tab', function () {
        currentTab = $(this).data('tab');
        $('.eval-tab').removeClass('active');
        $(this).addClass('active');
        renderCases();
    });

    $('#eval-results').on('click', '.btn-add-to', function () {
        const rid = $(this).data('rid');
        const target = $(this).data('target');
        const query = $(this).data('query');
        addQueryToResource(rid, target, query, $(this));
    });

    $('#eval-results').on('click', '.btn-eval-why', function () {
        const idx = $(this).data('idx');
        const cases = currentTab === 'failed' ? (evalData.failed_cases || []) : (evalData.passed_cases || []);
        const c = cases[idx];
        if (!c) return;
        const $panel = $(`.eval-why-panel[data-idx="${idx}"]`).filter(function () {
            return $(this).closest('.eval-case').data('idx') === idx;
        });
        if ($panel.is(':visible')) {
            $panel.slideUp(120);
            $(this).removeClass('active');
        } else {
            $panel.html(diagnoseFailedCase(c)).slideDown(140);
            $(this).addClass('active');
        }
    });

    // ✨ AI Diagnose — LLM reads the failure, returns a structured diagnosis
    // plus patches the user can apply with a single click.
    $('#eval-results').on('click', '.btn-eval-ai-diagnose', async function () {
        const idx = $(this).data('idx');
        const cases = currentTab === 'failed' ? (evalData.failed_cases || []) : (evalData.passed_cases || []);
        const c = cases[idx];
        if (!c) return;
        const $btn = $(this);
        const $panel = $(`.eval-why-panel[data-idx="${idx}"]`).filter(function () {
            return $(this).closest('.eval-case').data('idx') === idx;
        });
        // Toggle: if AI panel is already open, close it.
        if ($btn.hasClass('active')) {
            $panel.slideUp(120);
            $btn.removeClass('active');
            return;
        }
        $btn.prop('disabled', true).text('✨ Diagnosing…');
        $panel.html('<div class="ai-status-info ai-draft-status" style="display:block;">LLM is analyzing this failure…</div>').slideDown(120);
        try {
            const expectedRank = (c.top_results || []).findIndex(r => r.resource.id === c.resource_id) + 1;
            const payload = {
                query: c.test_query,
                expected_resource_id: c.resource_id,
                top_n: (c.top_results || []).length,
                expected_rank: expectedRank,  // 0 if not in top-K
                top_results: (c.top_results || []).map((r, i) => ({
                    resource_id: r.resource.id,
                    resource_name: r.resource.name,
                    matched_descriptor: r.matched_descriptor,
                    score: r.score,
                    rank: i + 1,
                })),
            };
            const diag = await API.aiDiagnoseFailure(payload);
            $panel.html(renderAiDiagnosis(diag, c)).hide().slideDown(140);
            $btn.addClass('active').prop('disabled', false).text('✨ AI Diagnose');
        } catch (e) {
            $panel.html(`<div class="ai-status-err ai-draft-status" style="display:block;">${escHtml(e.message || String(e))}</div>`);
            $btn.prop('disabled', false).text('✨ AI Diagnose');
        }
    });

    // Apply individual patches from the AI diagnosis panel.
    $('#eval-results').on('click', '.btn-ai-apply', async function () {
        const $btn = $(this);
        const action = $btn.data('action');
        if (!action || typeof action !== 'object') return;
        $btn.prop('disabled', true).text(i18n.t('mine.applying'));
        try {
            const resp = await API.aiApplyPatch([action]);
            if (resp.applied && resp.applied.length) {
                $btn.text(i18n.t('eval.ai_applied')).addClass('ai-applied');
                showToast(i18n.t('mine.applied_msg'), 'success');
            } else {
                const reason = resp.skipped && resp.skipped[0] && resp.skipped[0].reason ? resp.skipped[0].reason : 'no change';
                $btn.text(i18n.t('eval.ai_skipped')).prop('disabled', false);
                showToast(`${i18n.t('eval.ai_skipped')}: ${reason}`, 'warning');
            }
        } catch (e) {
            $btn.prop('disabled', false).text(i18n.t('eval.ai_apply'));
            showToast(e.message, 'error');
        }
    });

    $('#eval-results').on('click', '.btn-ai-apply-all', async function () {
        const $btn = $(this);
        const $panel = $btn.closest('.eval-why-panel');
        const $eligible = $panel.find('.btn-ai-apply').not('.ai-applied').not(':disabled');
        if (!$eligible.length) return;
        $btn.prop('disabled', true).text(i18n.t('mine.applying'));
        const actions = [];
        $eligible.each(function () { actions.push($(this).data('action')); });
        try {
            const resp = await API.aiApplyPatch(actions);
            $eligible.each(function () {
                $(this).prop('disabled', true).text(i18n.t('eval.ai_applied')).addClass('ai-applied');
            });
            const n = (resp.applied || []).length;
            const s = (resp.skipped || []).length;
            showToast(i18n.tf('mine.applied_skipped', {a: n, rest: s ? i18n.tf('mine.applied_skipped_with', {s}) : ''}), n ? 'success' : 'warning');
            $btn.text(i18n.tf('eval.ai_applied_count', {n})).prop('disabled', true);
        } catch (e) {
            $btn.prop('disabled', false).text(i18n.tf('eval.ai_apply_all', {n: actions.length}));
            showToast(e.message, 'error');
        }
    });

    $('#eval-history-list').on('click', '.eval-history-item', function (e) {
        if ($(e.target).closest('.eval-history-del').length) return;
        if ($(e.target).closest('.eval-history-cb').length) return;
        const id = $(this).data('id');
        showHistoryEntry(id);
    });

    $('#eval-history-list').on('click', '.eval-history-del', async function (e) {
        e.stopPropagation();
        const id = $(this).data('id');
        if (!await showConfirm('Delete this eval result?')) return;
        try {
            await API.deleteEvalResult(id);
            if (currentEvalId === id) currentEvalId = null;
            compareSelection = compareSelection.filter(x => x !== id);
            loadHistory();
        } catch (e) {
            showToast(e.message, 'error');
        }
    });

    $(document).on('click', '#btn-exit-compare', exitCompareMode);

    // ====== ✨ Recall Optimizer (L3 agentic loop) ======
    let optimizerController = null;  // AbortController for the in-flight stream
    let optimizerStartedAt = 0;
    let baselineMetrics = null;
    let optTotalIterations = 0;
    let optCurrentIter = 0;

    function paintOptProgress() {
        const $bar = $('#opt-progress');
        if (!optTotalIterations) {
            $bar.hide();
            return;
        }
        const pct = Math.min(100, Math.max(0,
            (optCurrentIter / optTotalIterations) * 100));
        $bar.show();
        $('#opt-progress-fill').css('width', pct.toFixed(1) + '%');
        const tpl = (window.i18n && window.i18n.tf)
            ? window.i18n.tf('opt.iter_progress', { iter: optCurrentIter, total: optTotalIterations })
            : null;
        $('#opt-progress-label').text(tpl || `Iteration ${optCurrentIter}/${optTotalIterations}`);
    }

    $('#btn-optimize').on('click', function () {
        $('#optimizer-modal').addClass('active');
    });
    $('#optimizer-close, #optimizer-cancel').on('click', function () {
        $('#optimizer-modal').removeClass('active');
    });

    function fmtPct(v) {
        if (v == null || isNaN(v)) return '—';
        return (v * 100).toFixed(1) + '%';
    }
    function fmtDelta(v) {
        if (v == null || isNaN(v)) return '';
        const cls = v > 0 ? 'opt-delta-up' : (v < 0 ? 'opt-delta-down' : '');
        const sign = v > 0 ? '+' : '';
        return `<span class="${cls}">${sign}${(v * 100).toFixed(2)}%</span>`;
    }
    function renderOptMetrics(baseline, current) {
        const d = current.recall - baseline.recall;
        $('#opt-metrics').html(`
            <div class="opt-metric"><div class="opt-metric-label">${escHtml(i18n.t('opt.baseline'))}</div><div class="opt-metric-val">${fmtPct(baseline.recall)} <span class="opt-metric-sub">${escHtml(i18n.t('opt.recall_at_n'))}</span></div></div>
            <div class="opt-metric"><div class="opt-metric-label">${escHtml(i18n.t('opt.current'))}</div><div class="opt-metric-val">${fmtPct(current.recall)} ${fmtDelta(d)}</div></div>
            <div class="opt-metric"><div class="opt-metric-label">${escHtml(i18n.t('opt.mrr_label'))}</div><div class="opt-metric-val">${current.mrr.toFixed(3)}</div></div>
        `);
    }

    function appendNode(html) {
        const $tree = $('#opt-tree');
        $tree.append(html);
        $tree[0].scrollTop = $tree[0].scrollHeight;
    }

    function actionIcon(t) {
        if (t === 'add_descriptors') return '<span class="ai-patch-icon ai-patch-add">+</span>';
        if (t === 'remove_descriptor') return '<span class="ai-patch-icon ai-patch-remove">−</span>';
        if (t === 'promote_test_query') return '<span class="ai-patch-icon ai-patch-promote">↑</span>';
        return '<span class="ai-patch-icon">·</span>';
    }
    function actionLabel(t) {
        if (t === 'add_descriptors') return i18n.t('opt.action_add');
        if (t === 'remove_descriptor') return i18n.t('opt.action_remove');
        if (t === 'promote_test_query') return i18n.t('opt.action_promote');
        return t || '';
    }

    function handleOptEvent(ev) {
        if (ev.type === 'run_started') {
            baselineMetrics = { recall: ev.baseline_recall, mrr: ev.baseline_mrr };
            renderOptMetrics(baselineMetrics, baselineMetrics);
            const goalText = ev.goal_recall != null
                ? i18n.tf('opt.goal_recall_geq', {pct: (ev.goal_recall*100).toFixed(0) + '%'})
                : i18n.t('opt.no_goal');
            const dryTag = ev.dry_run ? ` <span class="opt-dry-tag">${escHtml(i18n.t('opt.dry_run_tag'))}</span>` : '';
            $('#opt-summary').html(escHtml(i18n.tf('opt.summary_line', {q: ev.total_queries, f: ev.failed_count, goal: goalText, dry: ''})) + dryTag);
            // Iteration progress bar: track total + initialise to 0/N.
            // Subsequent iteration_started events advance it.
            optTotalIterations = ev.max_iterations || 0;
            optCurrentIter = 0;
            paintOptProgress();
            appendNode(`<div class="opt-node opt-node-system">
                <span class="opt-time">0.0s</span>
                <span class="opt-node-text">${escHtml(i18n.tf('opt.started_node', {topn: ev.top_n, pct: fmtPct(ev.baseline_recall), iters: ev.max_iterations, targets: ev.targets_per_iter}))}</span>
            </div>`);
            return;
        }
        const elapsed = ((Date.now() - optimizerStartedAt) / 1000).toFixed(1);
        if (ev.type === 'iteration_started') {
            optCurrentIter = ev.iter;
            paintOptProgress();
            appendNode(`<div class="opt-node opt-node-iter" data-iter="${ev.iter}">
                <div class="opt-node-head">
                    <span class="opt-time">${elapsed}s</span>
                    <span class="opt-iter-badge">${escHtml(i18n.tf('opt.iter_badge', {n: ev.iter}))}</span>
                    <span class="opt-node-text">${escHtml(i18n.tf('opt.iter_picking', {n: ev.target_count, pct: fmtPct(ev.current_recall)}))}</span>
                </div>
                <div class="opt-iter-children" id="opt-iter-${ev.iter}-kids"></div>
            </div>`);
            return;
        }
        if (ev.type === 'case_diagnosed') {
            const verdictBadge = ev.verdict ? `<span class="ai-diag-verdict ai-diag-verdict-${escHtml(String(ev.verdict).split('_')[0])}">${escHtml(ev.verdict)}</span>` : '';
            const actionsList = (ev.actions_preview || []).map(a => `${actionIcon(a.type)} <span class="opt-action-label">${escHtml(actionLabel(a.type))}</span>`).join(' ');
            const dryNote = ev.dry_run ? ` <span class="opt-dry-tag">${escHtml(i18n.t('opt.dry_run_lower'))}</span>` : '';
            const node = `<div class="opt-node opt-node-case">
                <span class="opt-time">${elapsed}s</span>
                <span class="opt-node-text"><strong>"${escHtml(ev.query)}"</strong> → ${escHtml(ev.expected_name || '?')}</span>
                ${verdictBadge}
                <span class="opt-patch-count">${escHtml(i18n.tf('opt.case_patches_n', {n: ev.patches_n}))}${dryNote}</span>
                <div class="opt-actions-preview">${actionsList}</div>
                ${ev.summary ? `<div class="opt-case-summary">${escHtml(ev.summary)}</div>` : ''}
            </div>`;
            $(`#opt-iter-${ev.iter}-kids`).append(node);
            return;
        }
        if (ev.type === 'case_failed') {
            $(`#opt-iter-${ev.iter}-kids`).append(`<div class="opt-node opt-node-case opt-node-err">
                <span class="opt-time">${elapsed}s</span>
                <span class="opt-node-text">${escHtml(i18n.tf('opt.case_failed_node', {q: ev.query, err: ev.error}))}</span>
            </div>`);
            return;
        }
        if (ev.type === 'patch_proposed') {
            $(`#opt-iter-${ev.iter}-kids`).append(`<div class="opt-node opt-node-patch opt-node-proposed">
                ${actionIcon(ev.action_type)}
                <span class="opt-node-text">${escHtml(i18n.tf('opt.patch_proposed_arrow_label', {action: actionLabel(ev.action_type)}))} <strong>${escHtml(ev.resource_name || ev.resource_id || '')}</strong> <span class="opt-proposed-tag">${escHtml(i18n.t('opt.proposed_tag'))}</span> ${escHtml(ev.detail || '')}</span>
            </div>`);
            return;
        }
        if (ev.type === 'patch_skipped') {
            $(`#opt-iter-${ev.iter}-kids`).append(`<div class="opt-node opt-node-patch opt-node-skipped">
                ${actionIcon(ev.action_type)}
                <span class="opt-node-text">${escHtml(i18n.tf('opt.patch_skipped_node', {action: actionLabel(ev.action_type), reason: ev.reason || ''}))}</span>
            </div>`);
            return;
        }
        if (ev.type === 'iteration_finished') {
            const delta = ev.delta_sim_recall || 0;
            const skipNote = ev.skipped_reason ? ` <span class="opt-skip">(${escHtml(ev.skipped_reason)})</span>` : '';
            $(`.opt-node-iter[data-iter="${ev.iter}"]`).append(`<div class="opt-iter-result">
                ${escHtml(i18n.tf('opt.iter_done', {iter: ev.iter, p: ev.patches_proposed, pct: fmtPct(ev.sim_recall), delta: ''}))} ${fmtDelta(delta)}${skipNote}
            </div>`);
            if (baselineMetrics && ev.sim_recall != null) {
                renderOptMetrics(baselineMetrics, { recall: ev.sim_recall, mrr: ev.sim_mrr });
            }
            // Tick the progress bar to the just-finished iteration count.
            optCurrentIter = ev.iter;
            paintOptProgress();
            return;
        }
        if (ev.type === 'run_finished') {
            $('#opt-summary').text(`${i18n.t('opt.stopped')} — ${ev.stop_reason}`);
            $('#opt-stop').hide();
            $('#opt-close').show();
            // Bar to 100% so the "done" state is unambiguous.
            if (optTotalIterations) {
                optCurrentIter = optTotalIterations;
                paintOptProgress();
            }
            const final = ev.sim_final || ev.final || { recall: 0, mrr: 0 };
            const baseline = ev.baseline || { recall: 0, mrr: 0 };
            const delta = (final.recall - baseline.recall);
            const proposedCount = ev.proposed != null ? ev.proposed : (ev.applied || 0);
            const isDryRun = !!ev.dry_run;
            const trayActions = (proposedCount > 0 && !isDryRun)
                ? `<button class="btn btn-sm btn-primary" id="opt-open-tray">${escHtml(i18n.tf('opt.review_patches', {n: proposedCount}))}</button>
                   <button class="btn btn-sm" id="opt-discard-run" data-run-id="${escHtml(ev.run_id || '')}">${escHtml(i18n.t('opt.discard_run'))}</button>`
                : '';
            $('#opt-final').show().html(`
                <div class="opt-final-head">${reasonLabel(ev.stop_reason)}</div>
                <div class="opt-final-metrics">
                    ${escHtml(i18n.t('opt.iterations'))} <strong>${ev.iterations}</strong> ·
                    ${escHtml(i18n.t('opt.patches_proposed'))} <strong>${proposedCount}</strong> ·
                    <span class="opt-sim-tag">${escHtml(i18n.t('opt.sim_tag'))}</span> ${escHtml(i18n.t('opt.recall'))} ${fmtPct(baseline.recall)} → <strong>${fmtPct(final.recall)}</strong> ${fmtDelta(delta)} ·
                    ${escHtml(i18n.t('opt.mrr'))} ${baseline.mrr.toFixed(3)} → <strong>${final.mrr.toFixed(3)}</strong>
                </div>
                <div class="opt-final-note">
                    ${escHtml(i18n.t('opt.note_simulated'))} <strong>${escHtml(i18n.t('opt.note_simulated_em'))}</strong> ${escHtml(i18n.t('opt.note_overlay'))} <strong>${escHtml(i18n.t('opt.note_not_modified'))}</strong>.
                    ${proposedCount > 0 && !isDryRun ? escHtml(i18n.t('opt.note_approve_to_apply')) : ''}
                </div>
                ${ev.summary ? `<div class="opt-final-summary">${escHtml(ev.summary)}</div>` : ''}
                <div class="opt-final-actions">${trayActions}</div>
            `);
            // Reload the tray to show the new run.
            loadPatchTray();
            return;
        }
        if (ev.type === 'error') {
            appendNode(`<div class="opt-node opt-node-system opt-node-err">
                <span class="opt-time">${elapsed}s</span>
                <span class="opt-node-text">${escHtml(i18n.tf('opt.error_node', {err: ev.error}))}</span>
            </div>`);
        }
    }

    function reasonLabel(reason) {
        const keyByReason = {
            goal_met: 'opt.reason_goal_met',
            goal_already_met: 'opt.reason_goal_already_met',
            max_iterations: 'opt.reason_max_iter',
            no_progress: 'opt.reason_no_progress',
            no_patches_to_apply: 'opt.reason_no_patches',
            no_test_queries: 'opt.reason_no_test_q',
            cancelled: 'opt.reason_cancelled',
            eval_error: 'opt.reason_eval_error',
        };
        const k = keyByReason[reason];
        return k ? i18n.t(k) : reason;
    }

    async function startOptimizer() {
        $('#optimizer-modal').removeClass('active');
        $('#opt-panel').show();
        $('#opt-tree').empty();
        $('#opt-final').hide().empty();
        $('#opt-stop').show();
        $('#opt-close').hide();
        $('#opt-summary').text(i18n.t('eval.starting'));
        $('#opt-metrics').empty();
        // Reset progress bar so a previous run's bar isn't visible.
        optTotalIterations = 0;
        optCurrentIter = 0;
        paintOptProgress();
        optimizerStartedAt = Date.now();
        baselineMetrics = null;

        const goalRecallVal = parseFloat($('#opt-goal-recall').val());
        const goal_recall = isNaN(goalRecallVal) ? null : goalRecallVal;
        const top_n = parseInt($('#opt-top-n').val(), 10) || 5;
        const max_iter = parseInt($('#opt-max-iter').val(), 10) || 5;
        const targets = parseInt($('#opt-targets').val(), 10) || 5;
        const allow_remove = $('#opt-allow-remove').is(':checked');
        const allow_promote = $('#opt-allow-promote').is(':checked');
        const dry_run = $('#opt-dry-run').is(':checked');

        optimizerController = new AbortController();
        try {
            const url = appendPool('/api/ai/optimize_recall');
            const resp = await fetch(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ goal_recall, top_n, max_iterations: max_iter, targets_per_iter: targets, allow_remove, allow_promote, dry_run }),
                signal: optimizerController.signal,
            });
            if (!resp.ok) {
                throw new Error(`HTTP ${resp.status}: ${await resp.text()}`);
            }
            const reader = resp.body.getReader();
            const decoder = new TextDecoder();
            let buffer = '';
            while (true) {
                const { done, value } = await reader.read();
                if (done) break;
                buffer += decoder.decode(value, { stream: true });
                let idx;
                while ((idx = buffer.indexOf('\n\n')) !== -1) {
                    const chunk = buffer.slice(0, idx);
                    buffer = buffer.slice(idx + 2);
                    for (const line of chunk.split('\n')) {
                        if (line.startsWith('data: ')) {
                            try { handleOptEvent(JSON.parse(line.slice(6))); }
                            catch (e) { console.error('bad event', line, e); }
                        }
                    }
                }
            }
        } catch (e) {
            if (e.name === 'AbortError') {
                appendNode(`<div class="opt-node opt-node-system">
                    <span class="opt-node-text">${escHtml(i18n.t('opt.connection_closed'))}</span>
                </div>`);
            } else {
                appendNode(`<div class="opt-node opt-node-system opt-node-err">
                    <span class="opt-node-text">${escHtml(i18n.t('opt.stream_error'))}: ${escHtml(e.message || String(e))}</span>
                </div>`);
            }
            $('#opt-stop').hide();
            $('#opt-close').show();
        } finally {
            optimizerController = null;
        }
    }

    $('#optimizer-go').on('click', startOptimizer);
    $('#opt-stop').on('click', function () {
        if (optimizerController) {
            optimizerController.abort();
            $('#opt-summary').text(i18n.t('opt.cancelling'));
        }
    });
    $('#opt-close').on('click', function () {
        $('#opt-panel').hide();
        $('#opt-tree').empty();
        $('#opt-final').hide();
    });
    $(document).on('click', '#opt-open-tray', async function () {
        const $btn = $(this);
        $btn.prop('disabled', true).text(i18n.t('opt.loading'));
        try {
            const data = await API.request('GET', '/api/patch_tray?status=pending');
            renderPatchTray(data);
            const total = (data.runs || []).reduce((s, r) => s + (r.pending || 0), 0);
            if (total === 0) {
                showToast(i18n.t('opt.tray_no_pending'), 'warning');
                $btn.prop('disabled', false).text(i18n.t('opt.review_btn_default'));
                return;
            }
            $('#opt-panel').hide();
            const $tray = $('#patch-tray');
            if ($tray.length) {
                $tray.show();
                $tray[0].scrollIntoView({ behavior: 'smooth', block: 'start' });
            }
        } catch (e) {
            showToast(i18n.tf('opt.tray_load_failed', {err: e.message || e}), 'error');
            $btn.prop('disabled', false).text(i18n.t('opt.review_btn_default'));
        }
    });
    $(document).on('click', '#opt-discard-run', async function () {
        const runId = $(this).data('run-id');
        if (!runId) return;
        if (!await showConfirm(i18n.t('opt.discard_confirm'))) return;
        try {
            const _r = await fetch(appendPool(`/api/patch_tray?run_id=${encodeURIComponent(runId)}`), { method: 'DELETE' });
            if (!_r.ok) {
                const err = await _r.json().catch(() => ({}));
                throw new Error(err.detail || `${_r.status} discard failed`);
            }
            $('#opt-panel').hide();
            loadPatchTray();
            showToast(i18n.t('opt.run_discarded'), 'success');
        } catch (e) {
            showToast(e.message, 'error');
        }
    });

    // ===== Patch Tray =====
    async function loadPatchTray() {
        try {
            const data = await API.request('GET', '/api/patch_tray?status=pending');
            renderPatchTray(data);
        } catch (e) {
            console.error('tray load failed', e);
        }
    }

    function renderPatchTray(data) {
        const runs = data.runs || [];
        const $tray = $('#patch-tray');
        if (!runs.length) {
            $tray.hide();
            return;
        }
        $tray.show();
        const totalPending = runs.reduce((s, r) => s + (r.pending || 0), 0);
        $('#patch-tray-summary').text(i18n.tf('opt.tray_pending_summary', {n: totalPending, r: runs.length}));
        $('#patch-tray-body').html(runs.map(renderTrayRun).join(''));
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

    function renderTrayRun(run) {
        const pendingPatches = run.patches.filter(p => p.status === 'pending');
        if (!pendingPatches.length) return '';
        const rows = pendingPatches.map(p => {
            const a = p.action || {};
            return `
                <tr data-patch-id="${escHtml(p.id)}">
                    <td><input type="checkbox" class="tray-row-cb" data-patch-id="${escHtml(p.id)}"></td>
                    <td>${actionIcon(a.type || p.action_type)}</td>
                    <td>${actionDescription({...a, resource_name: p.resource_name})}</td>
                    <td class="tray-meta">
                        <div class="tray-meta-line">"${escHtml(p.case_query || '')}"</div>
                        ${p.verdict ? `<div class="tray-meta-line"><span class="ai-diag-verdict ai-diag-verdict-${escHtml(String(p.verdict).split('_')[0])}">${escHtml(p.verdict)}</span></div>` : ''}
                    </td>
                    <td class="tray-actions">
                        <button class="btn btn-sm btn-primary tray-approve-one" data-patch-id="${escHtml(p.id)}">${escHtml(i18n.t('btn.approve'))}</button>
                        <button class="btn btn-sm tray-reject-one" data-patch-id="${escHtml(p.id)}">${escHtml(i18n.t('btn.reject'))}</button>
                    </td>
                </tr>`;
        }).join('');
        const ts = run.created_at ? new Date(run.created_at).toLocaleString() : '';
        // requested_by lives on the patch records, not the run summary the
        // server returns — pick the first patch's value as a proxy. All
        // patches in a single run share the same requester.
        const requestedBy = (run.patches && run.patches[0] && run.patches[0].requested_by) || '';
        const reqChip = requestedBy
            ? ` · <span class="tray-actor-chip" title="${escHtml(i18n.t('opt.tray_requested_by'))}">@${escHtml(requestedBy)}</span>`
            : '';
        return `
            <div class="tray-run" data-run-id="${escHtml(run.run_id)}">
                <div class="tray-run-head">
                    <span class="tray-run-title">${escHtml(i18n.t('opt.tray_run_label'))} <code>${escHtml((run.run_id || '').slice(0, 8))}</code></span>
                    <span class="tray-run-meta">${pendingPatches.length} ${escHtml(i18n.t('opt.tray_pending'))} · ${ts}${reqChip}</span>
                    <span class="opt-panel-spacer"></span>
                    <button class="btn btn-sm tray-toggle-all" data-run-id="${escHtml(run.run_id)}">${escHtml(i18n.t('opt.tray_select_all'))}</button>
                    <button class="btn btn-sm btn-primary tray-approve-selected" data-run-id="${escHtml(run.run_id)}" disabled>${escHtml(i18n.t('opt.tray_approve_selected'))}</button>
                    <button class="btn btn-sm tray-reject-selected" data-run-id="${escHtml(run.run_id)}" disabled>${escHtml(i18n.t('opt.tray_reject_selected'))}</button>
                    <button class="btn btn-sm btn-danger tray-discard" data-run-id="${escHtml(run.run_id)}">${escHtml(i18n.t('opt.tray_discard_run'))}</button>
                </div>
                <table class="tray-table">
                    <tbody>${rows}</tbody>
                </table>
            </div>
        `;
    }

    function selectedPatchIds(runId) {
        return $(`.tray-run[data-run-id="${runId}"] .tray-row-cb:checked`).map(function () {
            return $(this).data('patch-id');
        }).get();
    }
    function updateRunBulkButtons(runId) {
        const n = selectedPatchIds(runId).length;
        const $run = $(`.tray-run[data-run-id="${runId}"]`);
        $run.find('.tray-approve-selected').prop('disabled', n === 0).text(n ? i18n.tf('opt.tray_approve_n', {n}) : i18n.t('opt.tray_approve_selected'));
        $run.find('.tray-reject-selected').prop('disabled', n === 0).text(n ? i18n.tf('opt.tray_reject_n', {n}) : i18n.t('opt.tray_reject_selected'));
    }

    async function approvePatchIds(ids) {
        if (!ids.length) return;
        try {
            const _r = await fetch(appendPool('/api/patch_tray/approve'), {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ patch_ids: ids }),
            });
            if (!_r.ok) {
                const err = await _r.json().catch(() => ({}));
                throw new Error(err.detail || `${_r.status} approve failed`);
            }
            const resp = await _r.json();
            const a = (resp.applied || []).length;
            const s = (resp.skipped || []).length;
            if (a) showToast(s ? i18n.tf('opt.applied_some_with_skipped', {a, s}) : i18n.tf('opt.applied_some', {a}), 'success');
            else showToast(s ? i18n.tf('opt.no_applied_with_skipped', {s}) : i18n.t('opt.no_applied'), 'warning');
            loadPatchTray();
            if (typeof refreshApprovalsBadge === 'function') refreshApprovalsBadge();
            // Real eval recommendation: surface it once any patches applied.
            if (a) {
                showRealEvalReminder();
                // If the pool opted into auto-eval-after-approval, the
                // run kicks off in a background thread. Poll the
                // regression endpoint a couple of times so the banner
                // surfaces without a manual reload.
                setTimeout(() => { try { checkRegression(); } catch (_) {} }, 5000);
                setTimeout(() => { try { checkRegression(); loadHistory(); } catch (_) {} }, 30000);
            }
        } catch (e) {
            showToast(e.message, 'error');
        }
    }
    async function rejectPatchIds(ids) {
        if (!ids.length) return;
        try {
            const _r = await fetch(appendPool('/api/patch_tray/reject'), {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ patch_ids: ids }),
            });
            if (!_r.ok) {
                const err = await _r.json().catch(() => ({}));
                throw new Error(err.detail || `${_r.status} reject failed`);
            }
            showToast(i18n.tf('opt.rejected_msg', {n: ids.length}), 'info');
            loadPatchTray();
            if (typeof refreshApprovalsBadge === 'function') refreshApprovalsBadge();
        } catch (e) {
            showToast(e.message, 'error');
        }
    }

    function showRealEvalReminder() {
        // Insert a one-time banner above the tray prompting the user to
        // re-run real eval to confirm impact.
        if ($('#tray-real-eval-banner').length) return;
        const banner = `<div id="tray-real-eval-banner" class="tray-real-eval-banner">
            <span>${escHtml(i18n.t('opt.tray_real_eval_banner'))} <strong>${escHtml(i18n.t('opt.tray_real_eval_strong'))}</strong> ${escHtml(i18n.t('opt.tray_real_eval_tail'))}</span>
            <button class="btn btn-sm btn-primary" id="tray-run-real-eval">${escHtml(i18n.t('opt.tray_run_real_eval'))}</button>
        </div>`;
        $('#patch-tray-body').before(banner);
    }
    $(document).on('click', '#tray-run-real-eval', function () {
        $('#tray-real-eval-banner').remove();
        $('#btn-run-eval').click();
    });

    // Per-row & bulk handlers
    $(document).on('change', '.tray-row-cb', function () {
        const runId = $(this).closest('.tray-run').data('run-id');
        updateRunBulkButtons(runId);
    });
    $(document).on('click', '.tray-toggle-all', function () {
        const runId = $(this).data('run-id');
        const $run = $(`.tray-run[data-run-id="${runId}"]`);
        const $cbs = $run.find('.tray-row-cb');
        const allChecked = $cbs.length === $cbs.filter(':checked').length;
        $cbs.prop('checked', !allChecked);
        $(this).text(!allChecked ? i18n.t('opt.tray_deselect_all') : i18n.t('opt.tray_select_all'));
        updateRunBulkButtons(runId);
    });
    $(document).on('click', '.tray-approve-one', function () {
        approvePatchIds([$(this).data('patch-id')]);
    });
    $(document).on('click', '.tray-reject-one', function () {
        rejectPatchIds([$(this).data('patch-id')]);
    });
    $(document).on('click', '.tray-approve-selected', function () {
        approvePatchIds(selectedPatchIds($(this).data('run-id')));
    });
    $(document).on('click', '.tray-reject-selected', function () {
        rejectPatchIds(selectedPatchIds($(this).data('run-id')));
    });
    $(document).on('click', '.tray-discard', async function () {
        const runId = $(this).data('run-id');
        if (!await showConfirm(i18n.t('opt.discard_pending_confirm'))) return;
        try {
            const _r = await fetch(appendPool(`/api/patch_tray?run_id=${encodeURIComponent(runId)}`), { method: 'DELETE' });
            if (!_r.ok) {
                const err = await _r.json().catch(() => ({}));
                throw new Error(err.detail || `${_r.status} discard failed`);
            }
            loadPatchTray();
        } catch (e) {
            showToast(e.message, 'error');
        }
    });
    $(document).on('click', '#patch-tray-refresh', loadPatchTray);

    // Load tray on page mount + after any pool switch.
    waitForPool().then(() => { if (getPoolId()) loadPatchTray(); });
    onPoolChange(loadPatchTray);

    // Regression banner: poll on Eval page mount + after every successful run.
    waitForPool().then(() => { if (getPoolId()) checkRegression(); });
    onPoolChange(checkRegression);
    document.addEventListener('oxysourcing:lang-change', () => {
        if (lastRegression) renderRegressionBanner(lastRegression);
        if (currentTab === 'breakdown' && lastBreakdown) renderBreakdownTable(lastBreakdown);
        if (currentTab === 'clusters' && lastClusters) renderClusterCards(lastClusters);
    });
});

// ===== Regression banner =====
let lastRegression = null;

async function checkRegression() {
    try {
        const data = await API.getEvalRegressionCheck({});
        lastRegression = data;
        renderRegressionBanner(data);
    } catch (e) { /* silent — banner is opportunistic */ }
}

function renderRegressionBanner(data) {
    const $b = $('#eval-regression-banner');
    if (!data || !data.regressed) {
        $b.hide().empty();
        return;
    }
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const tf = window.i18n ? window.i18n.tf.bind(window.i18n) : (k, v) => k + JSON.stringify(v);
    const lines = [];
    if (data.regressed_recall) {
        lines.push(tf('eval.regression_recall', { drop: (data.recall_drop * 100).toFixed(1) }));
    }
    if (data.regressed_fp) {
        lines.push(tf('eval.regression_fp', { jump: (data.fp_jump * 100).toFixed(1) }));
    }
    $b.html(`
        <div class="eval-regression-icon">⚠️</div>
        <div class="eval-regression-body">
            <div class="eval-regression-title">${escHtml(t('eval.regression_title'))}</div>
            <div class="eval-regression-detail">${lines.map(escHtml).join(' · ')}</div>
        </div>
        <button class="btn btn-sm" id="eval-regression-compare">${escHtml(t('eval.regression_compare'))}</button>
        <button class="btn btn-sm" id="eval-regression-dismiss" title="${escHtml(t('eval.regression_dismiss'))}">×</button>
    `).show();
}
$(document).on('click', '#eval-regression-dismiss', function () {
    $('#eval-regression-banner').slideUp(180);
});
$(document).on('click', '#eval-regression-compare', function () {
    if (!lastRegression || !lastRegression.latest_id || !lastRegression.prev_id) return;
    // Drop the user into compare-mode by ticking the two history rows.
    const a = lastRegression.prev_id, b = lastRegression.latest_id;
    $(`.eval-history-cb[data-id="${a}"]`).prop('checked', true).trigger('change');
    $(`.eval-history-cb[data-id="${b}"]`).prop('checked', true).trigger('change');
});

// ===== "By segment" breakdown tab =====
let lastBreakdown = null;
let breakdownGroupBy = 'tag';

async function renderBreakdownTab() {
    const $c = $('#eval-results');
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const evalId = currentEvalId || (evalData && evalData.id) || null;
    if (!evalId) {
        // Live (unsaved) eval doesn't have an id yet. Persisted history
        // is the input — direct user to save first.
        $c.html(`<div class="empty-state">${escHtml(t('eval.breakdown_save_first'))}</div>`);
        return;
    }
    $c.html(`
        <div class="eval-breakdown-toolbar">
            <span class="form-kq-hint" data-i18n="eval.breakdown_label">Group by:</span>
            <select id="eval-breakdown-group">
                <option value="tag" data-i18n="eval.breakdown_group_tag">Tag</option>
                <option value="resource_id" data-i18n="eval.breakdown_group_resource">Resource</option>
            </select>
            <span class="form-kq-hint" data-i18n="eval.breakdown_custom_hint">or a custom field key:</span>
            <input type="text" id="eval-breakdown-custom" placeholder="e.g. region" data-i18n-placeholder="eval.breakdown_custom_ph" />
            <button class="btn btn-sm" id="eval-breakdown-go" data-i18n="eval.breakdown_apply">Apply</button>
        </div>
        <div id="eval-breakdown-table-wrap"><div class="form-kq-hint">${escHtml(t('eval.breakdown_loading'))}</div></div>
    `);
    $('#eval-breakdown-group').val(breakdownGroupBy.startsWith('custom.') ? 'tag' : breakdownGroupBy);
    if (breakdownGroupBy.startsWith('custom.')) {
        $('#eval-breakdown-custom').val(breakdownGroupBy.split('.', 2)[1]);
    }
    if (window.i18n && window.i18n.apply) window.i18n.apply($c[0]);
    await loadBreakdown(evalId, breakdownGroupBy);
}

async function loadBreakdown(evalId, groupBy) {
    try {
        const data = await API.getEvalBreakdown(evalId, groupBy);
        lastBreakdown = data;
        renderBreakdownTable(data);
    } catch (e) {
        $('#eval-breakdown-table-wrap').html(`<div class="empty-state">${escHtml(e.message || 'Failed')}</div>`);
    }
}

function renderBreakdownTable(data) {
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const segments = data.segments || [];
    if (!segments.length) {
        $('#eval-breakdown-table-wrap').html(`<div class="empty-state">${escHtml(t('eval.breakdown_empty'))}</div>`);
        return;
    }
    const fmt = v => (v == null ? '—' : (v * 100).toFixed(1) + '%');
    const rows = segments.map(s => {
        const recall = s.recall_at_n;
        const cls = recall < 0.5 ? 'eval-segment-bad' : recall < 0.8 ? 'eval-segment-warn' : 'eval-segment-ok';
        const worst = s.worst_case
            ? `<div class="eval-segment-worst">"${escHtml(s.worst_case.test_query || '')}" → ${
                s.worst_case.intercepted_by_name
                    ? escHtml(t('eval.breakdown_intercepted_by')) + ' <strong>' + escHtml(s.worst_case.intercepted_by_name) + '</strong>'
                    : escHtml(t('eval.breakdown_missed'))
              } ${s.worst_case.rank ? `<span class="form-kq-hint">(rank #${s.worst_case.rank})</span>` : ''}</div>`
            : '';
        return `
            <tr class="eval-segment-row ${cls}">
                <td><strong>${escHtml(s.key)}</strong></td>
                <td class="eval-segment-recall"><span class="eval-segment-bar" style="width:${Math.max(2, Math.min(100, recall * 100))}%"></span><span>${fmt(recall)}</span></td>
                <td>${fmt(s.weighted_recall_at_n)}</td>
                <td>${s.passed}/${s.total}</td>
                <td>${s.weighted_total}</td>
                <td>${worst}</td>
            </tr>
        `;
    }).join('');
    $('#eval-breakdown-table-wrap').html(`
        <table class="eval-breakdown-table">
            <thead>
                <tr>
                    <th>${escHtml(t('eval.breakdown_col_segment'))}</th>
                    <th>${escHtml(t('eval.breakdown_col_recall'))}</th>
                    <th>${escHtml(t('eval.breakdown_col_wrecall'))}</th>
                    <th>${escHtml(t('eval.breakdown_col_cases'))}</th>
                    <th>${escHtml(t('eval.breakdown_col_wtotal'))}</th>
                    <th>${escHtml(t('eval.breakdown_col_worst'))}</th>
                </tr>
            </thead>
            <tbody>${rows}</tbody>
        </table>
    `);
}

$(document).on('click', '#eval-breakdown-go', function () {
    const sel = $('#eval-breakdown-group').val();
    const custom = ($('#eval-breakdown-custom').val() || '').trim();
    breakdownGroupBy = custom ? `custom.${custom}` : sel;
    const evalId = currentEvalId || (evalData && evalData.id) || null;
    if (evalId) loadBreakdown(evalId, breakdownGroupBy);
});

// ===== "Cluster failures" tab =====
let lastClusters = null;
let clusterMode = 'intercepting_resource';

async function renderClustersTab() {
    const $c = $('#eval-results');
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const evalId = currentEvalId || (evalData && evalData.id) || null;
    if (!evalId) {
        $c.html(`<div class="empty-state">${escHtml(t('eval.clusters_save_first'))}</div>`);
        return;
    }
    $c.html(`
        <div class="eval-clusters-toolbar">
            <span class="form-kq-hint" data-i18n="eval.clusters_mode">Group by:</span>
            <select id="eval-clusters-mode">
                <option value="intercepting_resource" data-i18n="eval.clusters_mode_intercept">Intercepting resource</option>
                <option value="query_similarity" data-i18n="eval.clusters_mode_query">✨ Query similarity</option>
            </select>
            <button class="btn btn-sm" id="eval-clusters-go" data-i18n="eval.clusters_apply">Apply</button>
        </div>
        <p class="form-kq-hint" data-i18n="eval.clusters_intro">Groups failed cases so you can fix many at once. Intercepting resource = the resource that won top-1 — usually one greedy descriptor. Query similarity = paraphrases of the same intent — usually a missing descriptor on the expected resource.</p>
        <div id="eval-clusters-list"><div class="form-kq-hint">${escHtml(t('eval.clusters_loading'))}</div></div>
    `);
    $('#eval-clusters-mode').val(clusterMode);
    if (window.i18n && window.i18n.apply) window.i18n.apply($c[0]);
    await loadClusters(evalId, clusterMode);
}

async function loadClusters(evalId, mode) {
    try {
        const data = await API.clusterEvalFailures(evalId, mode);
        lastClusters = data;
        renderClusterCards(data);
    } catch (e) {
        $('#eval-clusters-list').html(`<div class="empty-state">${escHtml(e.message || 'Failed')}</div>`);
    }
}

function renderClusterCards(data) {
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const tf = window.i18n ? window.i18n.tf.bind(window.i18n) : (k, v) => k + JSON.stringify(v);
    const clusters = data.clusters || [];
    if (!clusters.length) {
        $('#eval-clusters-list').html(`<div class="empty-state">${escHtml(t('eval.clusters_empty'))}</div>`);
        return;
    }
    const cards = clusters.map((c, idx) => {
        const headLabel = data.mode === 'intercepting_resource'
            ? tf('eval.clusters_head_intercept', { name: c.label, n: c.size })
            : tf('eval.clusters_head_query', { rep: c.label, n: c.size });
        const expectedHtml = (c.expected_resources || []).map(e => `
            <span class="eval-cluster-expected">→ <strong>${escHtml(e.name || e.id)}</strong> (${Math.round(e.share * 100)}%)</span>
        `).join(' ');
        const memberRows = (c.members || []).map(m => `
            <div class="eval-cluster-member">
                <span class="eval-cluster-rank">${m.rank == null ? escHtml(t('eval.clusters_missed')) : '#' + m.rank}</span>
                <span class="eval-cluster-q">"${escHtml(m.test_query || '')}"</span>
                ${m.expected_resource_name ? `<span class="form-kq-hint">→ ${escHtml(m.expected_resource_name)}</span>` : ''}
                <a class="btn btn-sm" href="/recall.html?q=${encodeURIComponent(m.test_query || '')}" target="_blank">${escHtml(t('eval.clusters_replay'))}</a>
            </div>
        `).join('');
        return `
            <div class="eval-cluster-card" data-idx="${idx}">
                <div class="eval-cluster-head">
                    <span class="eval-cluster-rank-num">#${idx + 1}</span>
                    <span class="eval-cluster-size">${c.size}×</span>
                    <span class="eval-cluster-label">${escHtml(headLabel)}</span>
                </div>
                ${expectedHtml ? `<div class="eval-cluster-expected-row"><span class="form-kq-hint">${escHtml(t('eval.clusters_should_be'))}</span> ${expectedHtml}</div>` : ''}
                <div class="eval-cluster-members">${memberRows}${c.members_truncated ? `<div class="form-kq-hint">${escHtml(t('eval.clusters_truncated'))}</div>` : ''}</div>
            </div>
        `;
    }).join('');
    $('#eval-clusters-list').html(cards);
}

$(document).on('click', '#eval-clusters-go', function () {
    clusterMode = $('#eval-clusters-mode').val();
    const evalId = currentEvalId || (evalData && evalData.id) || null;
    if (evalId) loadClusters(evalId, clusterMode);
});
