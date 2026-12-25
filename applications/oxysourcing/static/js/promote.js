// Pool diff & promote workflow.
//
// Layout: two pool pickers → "Compute diff" → three sections (Changed,
// Only in source, Only in target). Each row has a checkbox and an action
// (create / update / delete). Bottom-right CTA promotes the selected
// items in one POST.

let allPools = [];
let lastDiff = null;
// Per-resource action selection: rid -> "create" | "update" | "delete" | null.
const selection = new Map();

function $$(sel, root) { return (root || document).querySelector(sel); }

function fmtPools() {
    const $a = $('#promote-pool-a').empty();
    const $b = $('#promote-pool-b').empty();
    if (!allPools.length) {
        const t = window.i18n ? window.i18n.t('promote.no_pools') : 'No pools available — create one on the Pools page.';
        $a.append(`<option value="">${escHtml(t)}</option>`);
        $b.append(`<option value="">${escHtml(t)}</option>`);
        return;
    }
    allPools.forEach(p => {
        const label = `${p.name} (${p.vector_backend}/${p.embedding_backend})`;
        $a.append(`<option value="${escHtml(p.id)}">${escHtml(label)}</option>`);
        $b.append(`<option value="${escHtml(p.id)}">${escHtml(label)}</option>`);
    });
    // Default A = current pool, B = next non-A. Lets the typical
    // staging→prod flow start one click in.
    const current = getPoolId();
    if (current && allPools.find(p => p.id === current)) {
        $('#promote-pool-a').val(current);
    }
    const aVal = $('#promote-pool-a').val();
    const bDefault = (allPools.find(p => p.id !== aVal) || allPools[0]).id;
    $('#promote-pool-b').val(bDefault);
}

async function loadPools() {
    try {
        allPools = await API.getPools();
    } catch (e) {
        allPools = [];
    }
    fmtPools();
}

async function runDiff() {
    const a = $('#promote-pool-a').val();
    const b = $('#promote-pool-b').val();
    if (!a || !b) return;
    if (a === b) {
        setStatus(window.i18n ? window.i18n.t('promote.same_pool') : 'Source and target are the same pool.', 'warn');
        return;
    }
    setStatus(window.i18n ? window.i18n.t('promote.computing') : 'Computing diff…', 'info');
    try {
        const _r = await fetch(`/api/pools/diff?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`);
        if (!_r.ok) {
            const err = await _r.json().catch(() => ({}));
            throw new Error(err.detail || `${_r.status} diff failed`);
        }
        const data = await _r.json();
        lastDiff = data;
        selection.clear();
        renderDiff(data);
        setStatus('', null);
    } catch (e) {
        setStatus((window.i18n ? window.i18n.t('promote.failed') : 'Diff failed') + ': ' + (e.message || e), 'error');
    }
}

function setStatus(text, kind) {
    const $s = $('#promote-status');
    if (!text) { $s.empty().attr('class', 'promote-status'); return; }
    $s.text(text).attr('class', 'promote-status promote-status-' + (kind || 'info'));
}

function renderDiff(data) {
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    $('#promote-results').show();
    const summary = window.i18n
        ? window.i18n.tf('promote.summary', {
            a: data.pool_a.name,
            b: data.pool_b.name,
            changed: data.changed.length,
            onlyA: data.only_in_a.length,
            onlyB: data.only_in_b.length,
            unchanged: data.unchanged_count,
          })
        : `${data.pool_a.name} → ${data.pool_b.name}: ${data.changed.length} changed, ${data.only_in_a.length} only in source, ${data.only_in_b.length} only in target, ${data.unchanged_count} unchanged.`;
    $('#promote-summary').text(summary);

    // Changed section
    if (data.changed.length) {
        $('#promote-section-changed').show();
        $('#changed-count').text(data.changed.length);
        $('#promote-list-changed').html(data.changed.map(c => renderChangedRow(c)).join(''));
    } else {
        $('#promote-section-changed').hide();
    }
    // Only in A → create
    if (data.only_in_a.length) {
        $('#promote-section-only-a').show();
        $('#only-a-count').text(data.only_in_a.length);
        $('#promote-list-only-a').html(data.only_in_a.map(r => renderSimpleRow(r, 'create')).join(''));
    } else {
        $('#promote-section-only-a').hide();
    }
    // Only in B → delete
    if (data.only_in_b.length) {
        $('#promote-section-only-b').show();
        $('#only-b-count').text(data.only_in_b.length);
        $('#promote-list-only-b').html(data.only_in_b.map(r => renderSimpleRow(r, 'delete')).join(''));
    } else {
        $('#promote-section-only-b').hide();
    }
    updateCounter();
}

function renderSimpleRow(r, action) {
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const aClass = action === 'delete' ? 'is-delete' : 'is-create';
    return `
        <div class="promote-row ${aClass}" data-rid="${escHtml(r.id)}" data-action="${action}">
            <input type="checkbox" class="promote-row-cb">
            <span class="promote-row-action">${escHtml(t('promote.action_' + action))}</span>
            <span class="promote-row-name">${escHtml(r.name)}</span>
            <code class="promote-row-id">${escHtml(r.id)}</code>
        </div>`;
}

function renderChangedRow(c) {
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const fieldKeys = Object.keys(c.fields || {});
    const fieldsSummary = fieldKeys.map(f => {
        const d = c.fields[f];
        if (d.kind === 'set') {
            const adds = (d.added_in_b || []).length;
            const rms = (d.removed_in_b || []).length;
            return `<span class="promote-field-pill"><strong>${escHtml(f)}</strong> +${adds}/-${rms}</span>`;
        }
        return `<span class="promote-field-pill promote-field-pill-value"><strong>${escHtml(f)}</strong></span>`;
    }).join('');
    const detailHtml = fieldKeys.map(f => {
        const d = c.fields[f];
        if (d.kind === 'set') {
            return `<div class="promote-field-detail">
                <div class="promote-field-detail-name">${escHtml(f)}</div>
                ${(d.added_in_b || []).length ? `<div class="promote-field-add">+ ${(d.added_in_b).map(s => `<span class="tag">${escHtml(s)}</span>`).join(' ')}</div>` : ''}
                ${(d.removed_in_b || []).length ? `<div class="promote-field-rm">− ${(d.removed_in_b).map(s => `<span class="tag">${escHtml(s)}</span>`).join(' ')}</div>` : ''}
            </div>`;
        }
        // value diff
        const a = (d.a == null) ? '' : (typeof d.a === 'string' ? d.a : JSON.stringify(d.a, null, 2));
        const b = (d.b == null) ? '' : (typeof d.b === 'string' ? d.b : JSON.stringify(d.b, null, 2));
        return `<div class="promote-field-detail">
            <div class="promote-field-detail-name">${escHtml(f)}</div>
            <div class="promote-field-side-by-side">
                <pre class="promote-pre promote-pre-a">${escHtml(a)}</pre>
                <pre class="promote-pre promote-pre-b">${escHtml(b)}</pre>
            </div>
        </div>`;
    }).join('');
    // For changed rows: B's "name" wins as the primary label since promoting
    // would write A's value over B's. Both names shown if they differ.
    const nameLine = c.name_a === c.name_b
        ? escHtml(c.name_a)
        : `${escHtml(c.name_a)} <span class="form-kq-hint">→</span> ${escHtml(c.name_b)}`;
    return `
        <div class="promote-row promote-row-expandable is-update" data-rid="${escHtml(c.id)}" data-action="update">
            <input type="checkbox" class="promote-row-cb">
            <span class="promote-row-action">${escHtml(t('promote.action_update'))}</span>
            <span class="promote-row-name">${nameLine}</span>
            <code class="promote-row-id">${escHtml(c.id)}</code>
            <div class="promote-row-fields">${fieldsSummary}</div>
            <button class="btn btn-sm promote-row-toggle" type="button" data-rid="${escHtml(c.id)}" title="${escHtml(t('promote.toggle_detail'))}">▾</button>
        </div>
        <div class="promote-row-detail" data-rid="${escHtml(c.id)}" style="display:none;">${detailHtml}</div>
    `;
}

function updateCounter() {
    const n = selection.size;
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    $('#promote-counter').text(window.i18n
        ? window.i18n.tf('promote.counter', {n})
        : `${n} selected`);
    $('#promote-go').prop('disabled', n === 0);
}

function setRow(rid, action) {
    if (action) selection.set(rid, action);
    else selection.delete(rid);
    const $cb = $(`.promote-row[data-rid="${rid}"] .promote-row-cb`);
    $cb.prop('checked', !!action);
    updateCounter();
}

async function runPromote() {
    if (!lastDiff || !selection.size) return;
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const items = [...selection.entries()].map(([rid, action]) => ({ resource_id: rid, action }));
    const msg = window.i18n
        ? window.i18n.tf('promote.confirm', { n: items.length, a: lastDiff.pool_a.name, b: lastDiff.pool_b.name })
        : `Apply ${items.length} change(s) from "${lastDiff.pool_a.name}" to "${lastDiff.pool_b.name}"?`;
    if (!await showConfirm(msg)) return;
    const $btn = $('#promote-go').prop('disabled', true);
    try {
        const _r = await fetch('/api/pools/promote', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                from_pool_id: lastDiff.pool_a.id,
                to_pool_id: lastDiff.pool_b.id,
                items,
            }),
        });
        if (!_r.ok) {
            const err = await _r.json().catch(() => ({}));
            throw new Error(err.detail || `${_r.status} promote failed`);
        }
        const resp = await _r.json();
        const a = (resp.applied || []).length;
        const s = (resp.skipped || []).length;
        showToast(window.i18n
            ? window.i18n.tf('promote.applied_msg', { a, s })
            : `Applied ${a}, skipped ${s}`,
            a ? 'success' : 'warning');
        // Re-run the diff so the just-promoted items disappear from the list.
        await runDiff();
    } catch (e) {
        showToast((window.i18n ? window.i18n.t('promote.failed') : 'Promote failed') + ': ' + (e.message || e), 'error');
    } finally {
        $btn.prop('disabled', false);
    }
}

$(function () {
    waitForPool().then(loadPools);
    $('#promote-diff').on('click', runDiff);
    $('#promote-go').on('click', runPromote);

    $('#promote-select-all-create').on('click', () => {
        $('.promote-row.is-create').each(function () {
            setRow($(this).data('rid'), 'create');
        });
    });
    $('#promote-select-all-update').on('click', () => {
        $('.promote-row.is-update').each(function () {
            setRow($(this).data('rid'), 'update');
        });
    });
    $('#promote-select-none').on('click', () => {
        selection.clear();
        $('.promote-row-cb').prop('checked', false);
        updateCounter();
    });

    // Per-row checkbox: uses the row's data-action (create/update/delete).
    $(document).on('change', '.promote-row-cb', function () {
        const $row = $(this).closest('.promote-row');
        const rid = $row.data('rid');
        const action = $row.data('action');
        setRow(rid, this.checked ? action : null);
    });

    // Expand/collapse the field-level detail on changed rows.
    $(document).on('click', '.promote-row-toggle', function (e) {
        e.stopPropagation();
        const rid = $(this).data('rid');
        const $det = $(`.promote-row-detail[data-rid="${rid}"]`);
        $det.toggle();
        $(this).text($det.is(':visible') ? '▴' : '▾');
    });

    document.addEventListener('oxysourcing:lang-change', () => {
        if (lastDiff) renderDiff(lastDiff);
    });
});
