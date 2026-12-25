let recallHistory = [];
let currentHistoryEntry = null;
let lastRawResponse = null;
let lastRequest = null; // { query, topK, mode }

function buildCurl(query, topK, mode, opts = {}) {
    const poolId = getPoolId();
    const origin = window.location.origin;
    const endpointId = opts.endpointId || 'default';
    const params = opts.params || {};
    if (mode === 'vectors') {
        const url = `${origin}/api/nearest_descriptors?query=${encodeURIComponent(query)}&top_k=${topK}&pool_id=${encodeURIComponent(poolId)}`;
        return `curl '${url}'`;
    }
    let url = `${origin}/api/recall?pool_id=${encodeURIComponent(poolId)}`;
    if (endpointId && endpointId !== 'default') {
        url += `&endpoint_id=${encodeURIComponent(endpointId)}`;
    }
    const body = { query, top_k: topK };
    if (params && Object.keys(params).length) body.params = params;
    return `curl -X POST '${url}' \\\n  -H 'Content-Type: application/json' \\\n  -d '${JSON.stringify(body)}'`;
}

function updateRawPane() {
    if (lastRawResponse === null) {
        $('#recall-raw-pre').text(window.i18n ? window.i18n.t('recall.no_request_yet') : 'No request sent yet.');
    } else {
        $('#recall-raw-pre').text(JSON.stringify(lastRawResponse, null, 2));
    }
}

async function loadHistory() {
    try {
        const url = appendPool('/api/recall_history?limit=50');
        const resp = await fetch(url);
        if (!resp.ok) throw new Error(`${resp.status} recall history failed`);
        recallHistory = await resp.json();
        renderHistory();
    } catch (e) {
        console.error(e);
    }
}

function renderHistory() {
    const $list = $('#recall-history-list');
    if (!recallHistory.length) {
        $list.html(`<div class="recall-history-empty">${escHtml(i18n.t('recall.no_history'))}</div>`);
        return;
    }
    $list.html(recallHistory.slice().reverse().map(h => `
        <div class="recall-history-item ${currentHistoryEntry && currentHistoryEntry.id === h.id ? 'active' : ''}" data-id="${h.id}">
            <button class="recall-history-del" data-id="${h.id}" title="Delete this entry">&times;</button>
            <div class="recall-history-query">${escHtml(h.query)}</div>
            <div class="recall-history-meta">
                <span>${h.mode === 'vectors' ? 'Vec' : 'Res'}</span>
                <span>k=${h.top_k}</span>
                <span>${h.result_count} results</span>
            </div>
        </div>
    `).join(''));
}

function showHistoryEntry(entry) {
    currentHistoryEntry = entry;
    $('#recall-query').val(entry.query);
    lastRequest = { query: entry.query, topK: entry.top_k, mode: entry.mode };
    lastRawResponse = { query: entry.query, results: entry.results };
    updateRawPane();
    $('#recall-timing').show().removeClass('timing-ok timing-err').text(i18n.tf('recall.history_results_n', {n: (entry.results || []).length}));
    if (entry.mode === 'vectors') {
        $('input[name="recall-mode"][value="vectors"]').prop('checked', true);
        renderHistoryVectorResults(entry.query, entry.results);
    } else {
        $('input[name="recall-mode"][value="resources"]').prop('checked', true);
        renderHistoryResourceResults(entry.query, entry.results);
    }
    renderHistory();
}

function renderHistoryResourceResults(query, results) {
    const $container = $('#recall-results');
    if (!results || !results.length) {
        $container.html(`<div class="empty-state">${escHtml(i18n.t('eval.history_no_results'))}</div>`);
        return;
    }
    $container.html(results.map(r => `
        <div class="recall-result-card">
            <div class="recall-result-header">
                <span class="recall-score">${(r.score * 100).toFixed(1)}%</span>
                ${r.resource_id
                    ? `<a class="recall-result-title recall-result-title-link" href="/resources.html?view=detail&id=${encodeURIComponent(r.resource_id)}">${escHtml(r.name)}</a>`
                    : `<span class="recall-result-title">${escHtml(r.name)}</span>`}
            </div>
            <div class="recall-matched">${escHtml(i18n.t('recall.matched'))} <em>${escHtml(r.matched)}</em></div>
            ${r.resource_id ? `<div class="recall-add-query">
                <span class="recall-add-label">${escHtml(i18n.t('recall.add_to_label'))}</span>
                ${renderAddToButtons(r.resource_id, query)}
            </div>` : ''}
        </div>
    `).join(''));
}

function renderHistoryVectorResults(query, results) {
    const $container = $('#recall-results');
    if (!results || !results.length) {
        $container.html(`<div class="empty-state">${escHtml(i18n.t('eval.history_no_results'))}</div>`);
        return;
    }
    $container.html(results.map((r, i) => `
        <div class="recall-result-card">
            <div class="recall-result-header">
                <span class="recall-rank">#${i + 1}</span>
                <span class="recall-score">${(r.score * 100).toFixed(1)}%</span>
                <span class="recall-result-title">${escHtml(r.descriptor)}</span>
            </div>
            <div class="recall-matched">${escHtml(i18n.t('recall.resource_label'))} <a href="/resources.html?view=detail&id=${encodeURIComponent(r.resource_id)}" class="recall-result-title-link">${escHtml(r.resource_name || r.resource_id.slice(0, 8))}</a></div>
            <div class="recall-add-query">
                <span class="recall-add-label">${escHtml(i18n.t('recall.add_to_label'))}</span>
                ${renderAddToButtons(r.resource_id, query)}
            </div>
        </div>
    `).join(''));
}

async function doRecall() {
    const $input = $('#recall-query');
    const query = $input.val().trim();
    if (!query) {
        // Empty-query click: don't silently no-op. Surface
        // the requirement and put focus where the user needs to type.
        const t = window.i18n ? window.i18n.t.bind(window.i18n) : (k) => k;
        showToast(t('recall.empty_query_toast') || 'Enter a query first.', 'warning');
        $input.focus();
        return;
    }
    const topK = parseInt($('#topk-slider').val());
    const mode = $('input[name="recall-mode"]:checked').val();
    const endpointId = $('#recall-endpoint-select').val() || 'default';
    const params = readEndpointParams();
    lastRequest = { query, topK, mode, endpointId, params };
    setUrlState({ q: query, k: topK, mode: mode === 'vectors' ? 'vectors' : null, ep: endpointId !== 'default' ? endpointId : null }, true);

    $('#recall-timing').show().text('...').removeClass('timing-ok timing-err');
    const t0 = performance.now();
    try {
        let resp;
        if (mode === 'vectors') {
            // Vector mode is unfiltered (raw nearest descriptors).
            resp = await API.nearestDescriptors(query, topK);
            renderVectorResults(query, resp.results);
        } else {
            resp = await API.recall(query, topK, { endpointId, params });
            renderResourceResults(query, resp.results);
        }
        const elapsed = performance.now() - t0;
        lastRawResponse = resp;
        updateRawPane();
        $('#recall-timing').addClass('timing-ok').text(i18n.tf('recall.timing_ms_results', {ms: elapsed.toFixed(0), n: (resp.results || []).length}));
        loadHistory();
    } catch (e) {
        const elapsed = performance.now() - t0;
        lastRawResponse = { error: e.message || String(e) };
        updateRawPane();
        $('#recall-timing').addClass('timing-err').text(i18n.tf('recall.timing_ms_error', {ms: elapsed.toFixed(0)}));
        showToast(e.message, 'error');
    }
}

async function refreshEndpointSelector() {
    const $sel = $('#recall-endpoint-select');
    const $info = $('#recall-endpoint-info');
    try {
        const eps = await API.listEndpoints(getPoolId());
        const items = [{ id: 'default', name: 'Default (no filter)', filter_expression: '' }, ...eps];
        $sel.empty();
        items.forEach(e => {
            $sel.append(`<option value="${e.id}">${e.name}</option>`);
        });
        // Cache items for the change handler.
        $sel.data('items', items);
        // Restore selection from URL state
        const s = getUrlState();
        if (s.ep) $sel.val(s.ep);
        updateEndpointInfo();
    } catch (e) {
        $sel.empty().append('<option value="default">Default (no filter)</option>');
    }
}

function updateEndpointInfo() {
    const $sel = $('#recall-endpoint-select');
    const $info = $('#recall-endpoint-info');
    const items = $sel.data('items') || [];
    const sel = items.find(e => e.id === $sel.val()) || items[0];
    if (!sel) {
        $info.hide().empty();
        renderEndpointParams([]);
        return;
    }
    // Always show the endpoint id (so users can copy it for API calls).
    // Built-in "default" endpoint shows id "default" — that's what to pass.
    const idChip = `<span class="recall-endpoint-info-label">ID:</span> <code class="recall-endpoint-info-id" title="Click to copy">${escHtml(sel.id)}</code>`;
    const filterChip = sel.filter_expression
        ? `<span class="recall-endpoint-info-label">Filter:</span> <code>${escHtml(sel.filter_expression)}</code>`
        : `<span class="form-kq-hint">no filter</span>`;
    $info.show().html(`${idChip} &nbsp;·&nbsp; ${filterChip}`);
    // Detect `{{name}}` placeholders and show input fields for them.
    renderEndpointParams(extractPlaceholders(sel.filter_expression || ''));
}

function extractPlaceholders(expr) {
    const re = /\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}/g;
    const out = [];
    const seen = new Set();
    let m;
    while ((m = re.exec(expr)) !== null) {
        if (!seen.has(m[1])) {
            seen.add(m[1]);
            out.push(m[1]);
        }
    }
    return out;
}

function renderEndpointParams(names) {
    const $box = $('#recall-endpoint-params');
    if (!names || !names.length) {
        $box.hide().empty();
        return;
    }
    $box.show().html(`
        <div class="recall-endpoint-params-label">Filter params <span class="form-kq-hint">(values for <code>{{name}}</code> placeholders)</span></div>
        <div class="recall-endpoint-params-grid">
            ${names.map(n => `
                <label class="recall-endpoint-param-row">
                    <span class="recall-endpoint-param-name"><code>${escHtml(n)}</code></span>
                    <input type="text" class="recall-endpoint-param-input" data-name="${escHtml(n)}" placeholder="Value for {{${escHtml(n)}}}">
                </label>
            `).join('')}
        </div>
    `);
}

function readEndpointParams() {
    const out = {};
    $('#recall-endpoint-params .recall-endpoint-param-input').each(function () {
        const name = $(this).data('name');
        const raw = ($(this).val() || '').trim();
        if (raw === '') return;
        // Best-effort coercion: ints / floats / true / false / arrays / fall back to string.
        if (/^-?\d+$/.test(raw)) {
            out[name] = parseInt(raw, 10);
        } else if (/^-?\d+\.\d+$/.test(raw)) {
            out[name] = parseFloat(raw);
        } else if (raw === 'true' || raw === 'false') {
            out[name] = raw === 'true';
        } else if (raw.startsWith('[') && raw.endsWith(']')) {
            try { out[name] = JSON.parse(raw); }
            catch (_) { out[name] = raw; }
        } else {
            out[name] = raw;
        }
    });
    return out;
}

function renderResourceResults(query, results) {
    const $container = $('#recall-results');
    if (!results.length) {
        $container.html(`<div class="empty-state">${escHtml(i18n.t('recall.no_matching_resources'))}</div>`);
        return;
    }
    $container.html(results.map((r, idx) => `
        <div class="recall-result-card" data-rid="${escHtml(r.resource.id)}" data-query="${escHtml(query)}" data-idx="${idx}">
            <div class="recall-result-header">
                <span class="recall-score">${(r.score * 100).toFixed(1)}%</span>
                <a class="recall-result-title recall-result-title-link" href="/resources.html?view=detail&id=${encodeURIComponent(r.resource.id)}">${escHtml(r.resource.name)}</a>
                <span class="opt-panel-spacer"></span>
                <button class="btn btn-sm recall-why-btn" type="button">${escHtml(i18n.t('recall.why_btn'))}</button>
            </div>
            <div class="recall-matched">${escHtml(i18n.t('recall.matched'))} <em>${escHtml(r.matched_descriptor)}</em></div>
            <div class="recall-result-tags">${renderTags(r.resource.tags)}</div>
            <div class="recall-value">${escHtml(r.resource.content)}</div>
            <div class="recall-add-query">
                <span class="recall-add-label">${escHtml(i18n.t('recall.add_to_label'))}</span>
                ${renderAddToButtons(r.resource.id, query)}
            </div>
            <div class="recall-why-panel" style="display:none;"></div>
        </div>
    `).join(''));
}

function renderVectorResults(query, results) {
    const $container = $('#recall-results');
    if (!results.length) {
        $container.html(`<div class="empty-state">${escHtml(i18n.t('recall.no_matching_vectors'))}</div>`);
        return;
    }
    $container.html(results.map((r, i) => `
        <div class="recall-result-card">
            <div class="recall-result-header">
                <span class="recall-rank">#${i + 1}</span>
                <span class="recall-score">${(r.score * 100).toFixed(1)}%</span>
                <span class="recall-result-title">${escHtml(r.descriptor)}</span>
            </div>
            <div class="recall-matched">${escHtml(i18n.t('recall.resource_label'))} <a href="/resources.html?view=detail&id=${encodeURIComponent(r.resource_id)}" class="recall-result-title-link">${escHtml(r.resource_name || r.resource_id.slice(0, 8))}</a></div>
            <div class="recall-add-query">
                <span class="recall-add-label">${escHtml(i18n.t('recall.add_to_label'))}</span>
                ${renderAddToButtons(r.resource_id, query)}
            </div>
        </div>
    `).join(''));
}

$(function () {
    waitForPool().then(async () => {
        if (!getPoolId()) return;
        // Restore query from URL
        const s = getUrlState();
        if (s.q) {
            $('#recall-query').val(s.q);
        }
        if (s.k) {
            $('#topk-slider').val(s.k).trigger('input');
        }
        if (s.mode === 'vectors') {
            $('input[name="recall-mode"][value="vectors"]').prop('checked', true);
        }
        await refreshEndpointSelector();
        loadHistory();
        if (s.q) doRecall();
    });

    onPoolChange(async () => {
        currentHistoryEntry = null;
        lastRawResponse = null;
        lastRequest = null;
        updateRawPane();
        $('#recall-timing').hide();
        $('#recall-results').html(`<div class="empty-state">${escHtml(i18n.t('recall.empty'))}</div>`);
        await refreshEndpointSelector();
        loadHistory();
    });

    // Re-render dynamic UI on language change.
    document.addEventListener('oxysourcing:lang-change', function () {
        // History list re-renders on each loadHistory(); cards rebuild from
        // last shown entry / last live response so all dynamic strings flip.
        loadHistory();
        if (currentHistoryEntry) {
            showHistoryEntry(currentHistoryEntry);
        } else if (lastRawResponse && lastRequest) {
            const mode = lastRequest.mode;
            const query = lastRequest.query;
            const results = lastRawResponse.results || [];
            if (mode === 'vectors') renderVectorResults(query, results);
            else renderResourceResults(query, results);
        } else if (!$('#recall-results').children().length || $('#recall-results .empty-state').length) {
            $('#recall-results').html(`<div class="empty-state">${escHtml(i18n.t('recall.empty'))}</div>`);
        }
    });

    $('#recall-endpoint-select').on('change', updateEndpointInfo);
    $(document).on('click', '.recall-endpoint-info-id', async function () {
        const id = $(this).text();
        try {
            await copyText(id);
            showToast(`Copied endpoint id: ${id}`, 'success');
        } catch (err) {
            showToast('Copy failed — id is: ' + id, 'info');
        }
    });

    $('#btn-recall').on('click', doRecall);
    $('#recall-query').on('keydown', function (e) { if (e.key === 'Enter') doRecall(); });
    $('#topk-slider').on('input', function () { $('#topk-value').text(this.value); });
    $('#recall-results').on('click', '.recall-result-card', function (e) {
        if ($(e.target).closest('.btn-add-to').length) return;
        $(this).toggleClass('expanded');
    });

    $('#recall-results').on('click', '.btn-add-to', function () {
        const rid = $(this).data('rid');
        const target = $(this).data('target');
        const query = $(this).data('query');
        addQueryToResource(rid, target, query, $(this));
    });

    $('#recall-history-list').on('click', '.recall-history-item', function (e) {
        if ($(e.target).closest('.recall-history-del').length) return;
        const id = $(this).data('id');
        const entry = recallHistory.find(h => h.id === id);
        if (entry) showHistoryEntry(entry);
    });

    $('#recall-history-list').on('click', '.recall-history-del', async function (e) {
        e.stopPropagation();
        const id = $(this).data('id');
        try {
            await API.deleteRecallEntry(id);
            if (currentHistoryEntry && currentHistoryEntry.id === id) currentHistoryEntry = null;
            loadHistory();
        } catch (err) {
            showToast(err.message, 'error');
        }
    });

    $('#btn-clear-history').on('click', async function () {
        if (!await showConfirm('Clear all recall history?')) return;
        try {
            await fetch(appendPool('/api/recall_history'), { method: 'DELETE' });
            recallHistory = [];
            currentHistoryEntry = null;
            renderHistory();
        } catch (e) {
            showToast(e.message, 'error');
        }
    });

    // View tabs (Formatted / Raw)
    $('.recall-view-tabs').on('click', '.recall-view-tab', function () {
        const view = $(this).data('view');
        $('.recall-view-tab').removeClass('active');
        $(this).addClass('active');
        $('.recall-view-pane').removeClass('active');
        $(`#recall-view-${view}`).addClass('active');
    });

    // Copy cURL
    $('#btn-copy-curl').on('click', function () {
        if (!lastRequest) {
            // No prior recall — synthesize a request snapshot from the current
            // form state so users can copy a cURL without having to run first.
            const query = $('#recall-query').val().trim();
            if (!query) { showToast('Enter a query first', 'warning'); return; }
            const topK = parseInt($('#topk-slider').val());
            const mode = $('input[name="recall-mode"]:checked').val();
            const endpointId = $('#recall-endpoint-select').val() || 'default';
            const params = readEndpointParams();
            lastRequest = { query, topK, mode, endpointId, params };
        }
        const r = lastRequest;
        const curl = buildCurl(r.query, r.topK, r.mode, { endpointId: r.endpointId, params: r.params });
        copyText(curl).then(() => {
            showToast('cURL copied to clipboard', 'success');
        }).catch(() => {
            showToast('Copy failed', 'error');
        });
    });

    // Keyboard shortcuts
    registerShortcut('/', () => { $('#recall-query').focus().select(); return true; });
    registerShortcut('Escape', () => {
        if (document.activeElement === document.getElementById('recall-query')) {
            $('#recall-query').blur();
            return true;
        }
        return false;
    });

    // ===== "Why this rank?" — per-result descriptor breakdown =====
    $(document).on('click', '.recall-why-btn', async function () {
        const $card = $(this).closest('.recall-result-card');
        const $panel = $card.find('.recall-why-panel');
        const rid = $card.data('rid');
        const query = String($card.data('query') || '');
        if ($panel.is(':visible')) {
            $panel.slideUp(120);
            $(this).text(i18n.t('recall.why_btn'));
            return;
        }
        $(this).prop('disabled', true).text(i18n.t('recall.why_loading'));
        try {
            const data = await API.explainRecall({
                queries: [query],
                resource_ids: [String(rid)],
            });
            $panel.html(renderWhyBreakdown(data, rid)).slideDown(140);
            $(this).text(i18n.t('recall.why_collapse'));
        } catch (e) {
            $panel.html(`<div class="empty-state form-kq-hint">${escHtml(i18n.t('recall.why_failed'))}: ${escHtml(e.message || e)}</div>`).slideDown(140);
            $(this).text(i18n.t('recall.why_btn'));
        } finally {
            $(this).prop('disabled', false);
        }
    });

    function renderWhyBreakdown(data, rid) {
        const q = (data.queries || [])[0];
        if (!q) return '';
        const block = (q.by_resource || {})[rid];
        if (!block || !block.descriptors || !block.descriptors.length) {
            return `<div class="empty-state form-kq-hint">${escHtml(i18n.t('recall.why_no_descriptors'))}</div>`;
        }
        // Threshold pulled from the page-level low-confidence value if
        // available (Insights / Eval share that knob conceptually); fall
        // back to 0.5. Used only to color the bars red below the line.
        const threshold = 0.5;
        const rows = block.descriptors.map((d, i) => {
            const pct = (d.score * 100).toFixed(1);
            const w = Math.max(2, Math.min(100, d.score * 100));
            const cls = d.score >= threshold ? 'recall-why-bar-ok' : 'recall-why-bar-low';
            const matched = d.is_matched
                ? `<span class="recall-why-matched-tag">${escHtml(i18n.t('recall.why_matched'))}</span>`
                : '';
            return `
                <div class="recall-why-row${d.is_matched ? ' recall-why-row-matched' : ''}">
                    <span class="recall-why-rank">#${i + 1}</span>
                    <span class="recall-why-score">${pct}%</span>
                    <div class="recall-why-bar-wrap">
                        <div class="recall-why-bar ${cls}" style="width:${w}%"></div>
                    </div>
                    <span class="recall-why-text">${escHtml(d.text)}</span>
                    ${matched}
                </div>`;
        }).join('');
        return `
            <div class="recall-why-head">
                <span>${escHtml(i18n.tf('recall.why_header', { count: block.descriptors.length, name: block.name }))}</span>
            </div>
            <div class="recall-why-rows">${rows}</div>
        `;
    }

    // ===== "Compare two queries" side-by-side =====
    $('#btn-recall-compare').on('click', () => $('#compare-modal').addClass('active'));
    $('#compare-close, #compare-cancel').on('click', () => $('#compare-modal').removeClass('active'));
    $('#compare-run').on('click', runCompare);

    async function runCompare() {
        const a = ($('#compare-q-a').val() || '').trim();
        const b = ($('#compare-q-b').val() || '').trim();
        if (!a || !b) {
            showToast(i18n.t('recall.compare_need_two'), 'warning');
            return;
        }
        const topK = parseInt($('#compare-topk').val(), 10) || 5;
        const $btn = $('#compare-run').prop('disabled', true).text(i18n.t('recall.compare_running'));
        try {
            const data = await API.explainRecall({ queries: [a, b], top_k: topK });
            renderCompareResults(data);
        } catch (e) {
            showToast(i18n.t('recall.compare_failed') + ': ' + (e.message || e), 'error');
        } finally {
            $btn.prop('disabled', false).text(i18n.t('recall.compare_run'));
        }
    }

    function renderCompareResults(data) {
        const qs = data.queries || [];
        if (qs.length < 2) return;
        const [qa, qb] = qs;
        // Build a union of every resource that appeared in either side's
        // top-K. We sort by max(score_a, score_b) so the most relevant
        // resources rank first regardless of which query they came from.
        const rids = new Set();
        (qa.top_results || []).forEach(r => rids.add(r.resource_id));
        (qb.top_results || []).forEach(r => rids.add(r.resource_id));
        const rows = [...rids].map(rid => {
            const a = (qa.top_results || []).find(r => r.resource_id === rid);
            const b = (qb.top_results || []).find(r => r.resource_id === rid);
            const sa = a ? a.score : ((qa.by_resource[rid] || {}).max_score || 0);
            const sb = b ? b.score : ((qb.by_resource[rid] || {}).max_score || 0);
            const name = (a || b || {}).resource_name || (qa.by_resource[rid] || {}).name || rid;
            return { rid, name, score_a: sa, score_b: sb, in_a: !!a, in_b: !!b };
        });
        rows.sort((x, y) => Math.max(y.score_a, y.score_b) - Math.max(x.score_a, x.score_b));

        const fmt = v => (v == null ? '—' : (v * 100).toFixed(1) + '%');
        const delta = (sa, sb) => {
            const d = sb - sa;
            const sign = d > 0 ? '+' : '';
            const cls = Math.abs(d) < 0.001 ? '' : (d > 0 ? 'recall-cmp-up' : 'recall-cmp-down');
            return `<span class="recall-cmp-delta ${cls}">${sign}${(d * 100).toFixed(1)}%</span>`;
        };
        const headerRow = `
            <tr>
                <th>${escHtml(i18n.t('recall.cmp_col_resource'))}</th>
                <th>"${escHtml(qa.query)}"</th>
                <th>"${escHtml(qb.query)}"</th>
                <th>Δ</th>
                <th></th>
            </tr>`;
        const bodyRows = rows.map(r => `
            <tr data-rid="${escHtml(r.rid)}">
                <td>
                    <a class="recall-cmp-name" href="/resources.html?view=detail&id=${encodeURIComponent(r.rid)}">${escHtml(r.name)}</a>
                </td>
                <td class="${r.in_a ? '' : 'recall-cmp-missing'}">${fmt(r.score_a)} ${r.in_a ? `<span class="recall-cmp-rank">#${(qa.top_results || []).findIndex(x => x.resource_id === r.rid) + 1}</span>` : `<span class="recall-cmp-out">${escHtml(i18n.t('recall.cmp_out_of_topk'))}</span>`}</td>
                <td class="${r.in_b ? '' : 'recall-cmp-missing'}">${fmt(r.score_b)} ${r.in_b ? `<span class="recall-cmp-rank">#${(qb.top_results || []).findIndex(x => x.resource_id === r.rid) + 1}</span>` : `<span class="recall-cmp-out">${escHtml(i18n.t('recall.cmp_out_of_topk'))}</span>`}</td>
                <td>${delta(r.score_a, r.score_b)}</td>
                <td><button class="btn btn-sm recall-cmp-explain-row" data-rid="${escHtml(r.rid)}">${escHtml(i18n.t('recall.cmp_explain'))}</button></td>
            </tr>
            <tr class="recall-cmp-detail-row" data-rid="${escHtml(r.rid)}" style="display:none;">
                <td colspan="5">${renderCompareDetail(qa, qb, r.rid)}</td>
            </tr>
        `).join('');
        $('#compare-results').html(`
            <div class="recall-cmp-summary">${escHtml(i18n.tf('recall.compare_summary', { n: rows.length }))}</div>
            <table class="recall-cmp-table">
                <thead>${headerRow}</thead>
                <tbody>${bodyRows}</tbody>
            </table>
        `);
    }

    function renderCompareDetail(qa, qb, rid) {
        const ra = (qa.by_resource || {})[rid];
        const rb = (qb.by_resource || {})[rid];
        if (!ra && !rb) return '';
        const aDescs = (ra && ra.descriptors) || [];
        const bDescs = (rb && rb.descriptors) || [];
        // Keyed lookup so we can show both queries' scores against the
        // same descriptor side-by-side.
        const bMap = new Map(bDescs.map(d => [d.text, d.score]));
        // Union of texts, sorted by max(a,b) score descending. We surface
        // every descriptor (not just top-N) since the whole point is
        // showing why one query missed.
        const texts = new Set(aDescs.map(d => d.text));
        bDescs.forEach(d => texts.add(d.text));
        const rows = [...texts].map(text => {
            const sa = (aDescs.find(d => d.text === text) || {}).score ?? null;
            const sb = bMap.has(text) ? bMap.get(text) : null;
            return { text, sa, sb };
        });
        rows.sort((x, y) => Math.max(y.sa || 0, y.sb || 0) - Math.max(x.sa || 0, x.sb || 0));
        const fmt = v => (v == null ? '—' : (v * 100).toFixed(1) + '%');
        const matchedA = (ra && ra.matched_descriptor) || '';
        const matchedB = (rb && rb.matched_descriptor) || '';
        const body = rows.map(r => `
            <tr>
                <td class="recall-cmp-detail-text">${escHtml(r.text)}${r.text === matchedA || r.text === matchedB ? ` <span class="recall-why-matched-tag">${escHtml(i18n.t('recall.why_matched'))}</span>` : ''}</td>
                <td>${fmt(r.sa)}</td>
                <td>${fmt(r.sb)}</td>
            </tr>`).join('');
        return `
            <table class="recall-cmp-detail-table">
                <thead>
                    <tr>
                        <th>${escHtml(i18n.t('recall.cmp_descriptor'))}</th>
                        <th>"${escHtml(qa.query)}"</th>
                        <th>"${escHtml(qb.query)}"</th>
                    </tr>
                </thead>
                <tbody>${body}</tbody>
            </table>`;
    }

    $(document).on('click', '.recall-cmp-explain-row', function () {
        const rid = $(this).data('rid');
        const $detail = $(`.recall-cmp-detail-row[data-rid="${rid}"]`);
        $detail.toggle();
        $(this).text($detail.is(':visible') ? i18n.t('recall.cmp_hide') : i18n.t('recall.cmp_explain'));
    });
});
