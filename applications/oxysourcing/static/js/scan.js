let scanResults = [];

async function runScan() {
    if (!getPoolId()) return;
    const threshold = parseFloat($('#threshold-slider').val());
    const $btn = $('#btn-scan');
    const $loading = $('#scan-loading');
    $btn.prop('disabled', true);
    $loading.show();
    try {
        const url = appendPool(`/api/scan?threshold=${threshold}`);
        const resp = await fetch(url);
        if (!resp.ok) throw new Error(`${resp.status} scan failed`);
        scanResults = await resp.json();
        renderSummary();
        renderResults();
    } catch (e) {
        showToast(e.message || i18n.t('scan.failed_default'), 'error');
    } finally {
        $btn.prop('disabled', false);
        $loading.hide();
    }
}

function renderSummary() {
    const $summary = $('#scan-summary');
    if (!scanResults.length) {
        $summary.hide();
        return;
    }
    const dupes = scanResults.filter(r => r.type === 'duplicate').length;
    const conflicts = scanResults.filter(r => r.type === 'conflict').length;
    const similar = scanResults.filter(r => r.type === 'similar').length;
    $summary.html(`
        <span class="scan-badge scan-badge-duplicate">${escHtml(i18n.tf('scan.badge_duplicate', {n: dupes}))}</span>
        <span class="scan-badge scan-badge-conflict">${escHtml(i18n.tf('scan.badge_conflict', {n: conflicts}))}</span>
        <span class="scan-badge scan-badge-similar">${escHtml(i18n.tf('scan.badge_similar', {n: similar}))}</span>
        <span class="scan-badge">${escHtml(i18n.tf('scan.badge_total', {n: scanResults.length}))}</span>
    `).show();
}

function typeLabel(t) {
    const k = 'scan.type_' + t;
    const v = window.i18n ? window.i18n.t(k) : k;
    return (v && v !== k) ? v : t;
}

function renderResults() {
    const $container = $('#scan-results');
    if (!scanResults.length) {
        $container.html(`<div class="empty-state">${escHtml(i18n.t('scan.no_issues'))}</div>`);
        return;
    }
    const tResource = i18n.t('scan.label_resource');
    const tDescriptor = i18n.t('scan.label_descriptor');
    $container.html(scanResults.map((issue, idx) => `
        <div class="scan-issue scan-issue-${issue.type}" data-idx="${idx}">
            <div class="scan-issue-header">
                <span class="scan-type-badge scan-type-${issue.type}">${escHtml(typeLabel(issue.type))}</span>
                <span class="scan-score">${(issue.score * 100).toFixed(1)}%</span>
            </div>
            <div class="scan-issue-body">
                <div class="scan-side scan-side-a">
                    <div class="scan-row scan-row-resource">
                        <span class="scan-row-label">${escHtml(tResource)}</span>
                        <span class="scan-resource-name">${escHtml(issue.resource_a.name)}</span>
                    </div>
                    <div class="scan-row scan-row-descriptor">
                        <span class="scan-row-label">${escHtml(tDescriptor)}</span>
                        <span class="scan-descriptor">${escHtml(issue.resource_a.descriptor)}</span>
                    </div>
                    <div class="scan-actions">
                        <button class="btn btn-sm btn-resolve" data-idx="${idx}" data-side="a" data-action="remove">${escHtml(i18n.t('scan.btn_remove'))}</button>
                        <button class="btn btn-sm btn-resolve" data-idx="${idx}" data-side="a" data-action="move_to_candidates">${escHtml(i18n.t('scan.btn_to_candidates'))}</button>
                        <button class="btn btn-sm btn-resolve" data-idx="${idx}" data-side="a" data-action="move_to_test_queries">${escHtml(i18n.t('scan.btn_to_test_queries'))}</button>
                    </div>
                </div>
                <div class="scan-vs">${escHtml(i18n.t('scan.vs'))}</div>
                <div class="scan-side scan-side-b">
                    <div class="scan-row scan-row-resource">
                        <span class="scan-row-label">${escHtml(tResource)}</span>
                        <span class="scan-resource-name">${escHtml(issue.resource_b.name)}</span>
                    </div>
                    <div class="scan-row scan-row-descriptor">
                        <span class="scan-row-label">${escHtml(tDescriptor)}</span>
                        <span class="scan-descriptor">${escHtml(issue.resource_b.descriptor)}</span>
                    </div>
                    <div class="scan-actions">
                        <button class="btn btn-sm btn-resolve" data-idx="${idx}" data-side="b" data-action="remove">${escHtml(i18n.t('scan.btn_remove'))}</button>
                        <button class="btn btn-sm btn-resolve" data-idx="${idx}" data-side="b" data-action="move_to_candidates">${escHtml(i18n.t('scan.btn_to_candidates'))}</button>
                        <button class="btn btn-sm btn-resolve" data-idx="${idx}" data-side="b" data-action="move_to_test_queries">${escHtml(i18n.t('scan.btn_to_test_queries'))}</button>
                    </div>
                </div>
            </div>
        </div>
    `).join(''));
}

async function resolveIssue(idx, side, action) {
    const issue = scanResults[idx];
    if (!issue) return;
    const target = side === 'a' ? issue.resource_a : issue.resource_b;
    try {
        const url = appendPool('/api/scan/resolve');
        const resp = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                resource_id: target.id,
                descriptor: target.descriptor,
                action: action,
            }),
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            throw new Error(err.detail || 'Failed');
        }
        showToast(i18n.tf('scan.resolved_msg', {action: action.replace(/_/g, ' '), descriptor: target.descriptor, name: target.name}), 'success');
        // Remove resolved issue and re-render
        scanResults.splice(idx, 1);
        renderSummary();
        renderResults();
    } catch (e) {
        showToast(e.message, 'error');
    }
}

$(function () {
    waitForPool();

    $('#threshold-slider').on('input', function () {
        $('#threshold-value').text(parseFloat(this.value).toFixed(2));
    });

    $('#btn-scan').on('click', runScan);

    $('#scan-results').on('click', '.btn-resolve', async function () {
        const $btn = $(this);
        if ($btn.prop('disabled')) return;
        const idx = $btn.data('idx');
        const side = $btn.data('side');
        const action = $btn.data('action');
        if (!await showConfirm(i18n.tf('scan.confirm_action', {action: action.replace(/_/g, ' ')}))) return;
        // Lock the row's resolve buttons while the API call is in flight.
        // After resolveIssue completes the row is
        // re-rendered so the original button reference is gone — that's
        // fine; the disable is only needed during the request itself.
        const $row = $btn.closest('tr, .scan-issue, li').length
            ? $btn.closest('tr, .scan-issue, li')
            : $btn.parent();
        const $siblings = $row.find('.btn-resolve');
        $siblings.prop('disabled', true);
        try {
            await resolveIssue(idx, side, action);
        } finally {
            $siblings.prop('disabled', false);
        }
    });

    document.addEventListener('oxysourcing:lang-change', function () {
        renderSummary();
        renderResults();
    });
});
