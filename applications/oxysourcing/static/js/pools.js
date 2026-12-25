// === Pools page ===
// Adds two new responsibilities on top of the original card list:
//   1. Pool create form lets you define an immutable list of custom fields
//      (key/label/type) that every resource in the pool will carry.
//   2. Each pool card has a "Endpoints" button opening a modal where the user
//      manages saved recall endpoints (named filter expressions).

let currentEndpointPoolId = null;
let currentEndpointId = null;
let endpointFilterDebounce = null;

async function loadPools() {
    try {
        const pools = await API.getPools();
        renderPools(pools);
        pools.forEach(p => loadPoolStats(p.id));
        pools.forEach(p => loadPoolEndpointCount(p.id));
        pools.forEach(p => loadPoolAutopilotStatus(p.id));
        renderActivePoolHealth(pools);
    } catch (e) {
        console.error(e);
    }
}

async function renderActivePoolHealth(pools) {
    const $bar = $('#pool-health-bar');
    const activeId = getPoolId();
    const active = pools.find(p => p.id === activeId);
    if (!active) {
        $bar.hide();
        return;
    }
    $bar.show().html(`
        <div class="pool-health-row">
            <span class="pool-health-label">${escHtml(i18n.t('pool.health.active'))}</span>
            <strong>${escHtml(active.name)}</strong>
            <span class="pool-health-status pool-health-status-checking">${escHtml(i18n.t('pool.health.checking'))}</span>
        </div>
    `);
    try {
        const h = await API.getPoolHealth(activeId);
        const overallOk = h.embedding_ok && h.vector_ok;
        const cls = overallOk ? 'pool-health-status-ok' : 'pool-health-status-err';
        const lines = [];
        if (h.embedding_ok) {
            lines.push(`<span class="pool-health-pill pool-health-pill-ok">${escHtml(i18n.tf('pool.health.embedding_ok', {dim: h.embedding_dim}))}</span>`);
        } else {
            lines.push(`<span class="pool-health-pill pool-health-pill-err" title="${escHtml(h.embedding_error || '')}">${escHtml(i18n.t('pool.health.embedding_err'))}</span>`);
        }
        if (h.vector_ok) {
            lines.push(`<span class="pool-health-pill pool-health-pill-ok">${escHtml(i18n.tf('pool.health.vectors_ok', {n: h.vector_total}))}</span>`);
        } else {
            lines.push(`<span class="pool-health-pill pool-health-pill-err" title="${escHtml(h.vector_error || '')}">${escHtml(i18n.t('pool.health.vectors_err'))}</span>`);
        }
        $bar.html(`
            <div class="pool-health-row">
                <span class="pool-health-label">${escHtml(i18n.t('pool.health.active'))}</span>
                <strong>${escHtml(active.name)}</strong>
                <span class="pool-health-status ${cls}">${escHtml(overallOk ? i18n.t('pool.health.healthy') : i18n.t('pool.health.issue'))}</span>
                <div class="pool-health-pills">${lines.join('')}</div>
            </div>
            ${!overallOk ? `<div class="pool-health-detail">${escHtml(h.embedding_error || h.vector_error || i18n.t('pool.health.see_logs'))}</div>` : ''}
        `);
    } catch (e) {
        $bar.html(`
            <div class="pool-health-row">
                <span class="pool-health-label">${escHtml(i18n.t('pool.health.active'))}</span>
                <strong>${escHtml(active.name)}</strong>
                <span class="pool-health-status pool-health-status-err">${escHtml(i18n.t('pool.health.check_failed'))}</span>
                <div class="pool-health-detail">${escHtml(e.message || String(e))}</div>
            </div>
        `);
    }
}

async function loadPoolStats(poolId) {
    try {
        const stats = await API.getPoolStats(poolId);
        const $card = $(`.pool-card[data-id="${poolId}"]`);
        $card.find('.pool-stat-resources').text(stats.resource_count);
        $card.find('.pool-stat-descriptors').text(stats.descriptor_count);
        $card.find('.pool-stat-candidates').text(stats.candidate_count);
        $card.find('.pool-stat-queries').text(stats.test_query_count);
        $card.find('.pool-stat-vectors').text(stats.vector_total);
    } catch (e) {
        // ignore stats failure
    }
}

async function loadPoolEndpointCount(poolId) {
    try {
        const list = await API.listEndpoints(poolId);
        const count = (list || []).length;
        const $card = $(`.pool-card[data-id="${poolId}"]`);
        const label = count === 0 ? i18n.t('pool.card.endpoints_default') : i18n.tf('pool.card.endpoints_default_plus', {n: count});
        $card.find('.pool-endpoint-summary').text(label);
    } catch (e) { /* silent */ }
}

async function loadPoolAutopilotStatus(poolId) {
    try {
        const s = await API.getPoolAutopilotStatus(poolId);
        const $slot = $(`.pool-card[data-id="${poolId}"] .pool-card-status`);
        $slot.html(renderAutopilotPill(s));
    } catch (e) { /* silent */ }
}

// `relativeTime()` was promoted to common.js so eval /
// mine / audit can share it. The shared version also falls back to a
// full date for >30-day-old events; that wasn't needed here originally
// (autopilot ticks are minutes-scale) but the new behaviour is fine.

function renderAutopilotPill(s) {
    if (!s) return '';
    if (!s.enabled) {
        // De-emphasized off-state. Hidden entirely so clean layouts don't
        // show "off" pills on pools that never opted in.
        return '';
    }
    const t = i18n.t.bind(i18n);
    let kind = 'ok';      // green   — running, no breach
    let icon = '🟢';
    let text = t('pool.card.ap_healthy');
    let detail = '';
    if (s.in_circuit_cooldown) {
        kind = 'err';
        icon = '🔴';
        text = t('pool.card.ap_paused');
        detail = t('pool.card.ap_paused_detail');
    } else if (s.active_breach_count > 0) {
        kind = 'warn';
        icon = '🟡';
        text = i18n.tf('pool.card.ap_breach', { n: s.active_breach_count });
        detail = s.active_breach_summary || '';
    }
    const tickAgo = s.last_tick_ts ? relativeTime(s.last_tick_ts) : t('pool.card.ap_no_ticks');
    const tickLabel = s.last_tick_ts
        ? i18n.tf('pool.card.ap_last_tick', { ago: tickAgo })
        : t('pool.card.ap_no_ticks');
    const pendingChip = (s.pending_patches || 0) > 0
        ? `<a class="pool-ap-pending" href="/approvals.html?pool_id=${encodeURIComponent(s.pool_id)}" title="${escHtml(t('pool.card.ap_pending_title'))}">${escHtml(i18n.tf('pool.card.ap_pending', { n: s.pending_patches }))}</a>`
        : '';
    return `
        <span class="pool-ap-pill pool-ap-pill-${kind}" title="${escHtml(detail || text)}">
            <span class="pool-ap-pill-icon">${icon}</span>
            <span class="pool-ap-pill-text">${escHtml(text)}</span>
            <span class="pool-ap-pill-tick">· ${escHtml(tickLabel)}</span>
        </span>
        ${pendingChip}
    `;
}

function renderPools(pools) {
    const $list = $('#pool-list');
    if (!pools.length) {
        $list.html(`<div class="empty-state" style="padding:60px 20px;text-align:center;">
            <div style="font-size:40px;opacity:0.4;margin-bottom:12px;">🗂</div>
            <div style="font-size:15px;font-weight:600;margin-bottom:6px;">${escHtml(i18n.t('pool.list.empty'))}</div>
        </div>`);
        return;
    }
    const currentId = getPoolId();
    $list.html(pools.map(p => {
        const fieldsLabel = (p.custom_fields && p.custom_fields.length)
            ? p.custom_fields.map(f => `<span class="tag">${escHtml(f.key)}: ${escHtml(f.type)}</span>`).join(' ')
            : `<span class="form-kq-hint">${escHtml(i18n.t('pool.card.fields_none'))}</span>`;
        // Embedding model only carries information when the backend is OpenAI
        // (user-supplied). Triton's "model" is implicit (server config), so the
        // backend echoes back the placeholder string "triton" — redundant with
        // the embedding-backend tag right next to it. Hide it in that case to
        // align with the create-pool form, which only exposes the model input
        // for the openai backend.
        const showModel = p.embedding_backend === 'openai' && p.embedding_model && p.embedding_model !== p.embedding_backend;
        return `
        <div class="pool-card ${p.id === currentId ? 'pool-active' : ''}" data-id="${p.id}">
            <div class="pool-card-identity">
                <div class="pool-card-header">
                    <span class="pool-card-name">${escHtml(p.name)}</span>
                    ${p.id === currentId ? `<span class="pool-badge-active">${escHtml(i18n.t('pool.card.active_badge'))}</span>` : ''}
                    <span class="pool-card-status"></span>
                </div>
                <div class="pool-card-id" data-pool-id="${escHtml(p.id)}" title="Click to copy">${p.id}</div>
                <div class="pool-card-info">
                    <span class="tag">${p.vector_backend}</span>
                    <span class="tag">${p.embedding_backend}</span>
                    ${showModel ? `<span class="pool-card-model" title="${escHtml(i18n.t('pool.card.embedding_model_title'))}">${escHtml(p.embedding_model)}</span>` : ''}
                </div>
                <div class="pool-card-actions">
                    <button class="btn btn-sm btn-pool-select" data-id="${p.id}" ${p.id === currentId ? 'disabled' : ''}>
                        ${escHtml(p.id === currentId ? i18n.t('pool.current') : i18n.t('pool.switch_to'))}
                    </button>
                    <button class="btn btn-sm btn-pool-endpoints" data-id="${p.id}" data-name="${escHtml(p.name)}">
                        ${escHtml(i18n.t('pool.card.endpoints_btn'))} (<span class="pool-endpoint-summary">…</span>)
                    </button>
                    <button class="btn btn-sm btn-ai btn-pool-autopilot" data-id="${p.id}" data-name="${escHtml(p.name)}" title="${escHtml(i18n.t('pool.card.autopilot_title'))}">${escHtml(i18n.t('pool.autopilot'))}</button>
                    <button class="btn btn-sm btn-danger btn-pool-delete" data-id="${p.id}">${escHtml(i18n.t('pool.card.delete'))}</button>
                </div>
            </div>
            <div class="pool-card-fields">
                <div class="pool-card-fields-label">${escHtml(i18n.t('pool.card.custom_fields_label'))}</div>
                <div class="pool-card-fields-list">${fieldsLabel}</div>
            </div>
            <div class="pool-card-stats">
                <div class="pool-stat"><span class="pool-stat-value pool-stat-resources">-</span><span class="pool-stat-label">${escHtml(i18n.t('pool.card.stat_resources'))}</span></div>
                <div class="pool-stat"><span class="pool-stat-value pool-stat-descriptors">-</span><span class="pool-stat-label">${escHtml(i18n.t('pool.card.stat_descriptors'))}</span></div>
                <div class="pool-stat"><span class="pool-stat-value pool-stat-candidates">-</span><span class="pool-stat-label">${escHtml(i18n.t('pool.card.stat_candidates'))}</span></div>
                <div class="pool-stat"><span class="pool-stat-value pool-stat-queries">-</span><span class="pool-stat-label">${escHtml(i18n.t('pool.card.stat_queries'))}</span></div>
                <div class="pool-stat"><span class="pool-stat-value pool-stat-vectors">-</span><span class="pool-stat-label">${escHtml(i18n.t('pool.card.stat_vectors'))}</span></div>
            </div>
        </div>`;
    }).join(''));
}

// === Custom-fields editor in the Create Pool modal ===

function renderPoolFieldsList(fields) {
    const $list = $('#pool-fields-list');
    if (!fields.length) {
        $list.html(`<div class="form-kq-hint pool-fields-empty">${escHtml(i18n.t('pool.fields.empty_hint'))}</div>`);
        return;
    }
    $list.html(fields.map((f, i) => `
        <div class="pool-field-row" data-idx="${i}">
            <input type="text" class="pool-field-key" placeholder="${escHtml(i18n.t('pool.fields.ph_key'))}" value="${escHtml(f.key || '')}">
            <input type="text" class="pool-field-label" placeholder="${escHtml(i18n.t('pool.fields.ph_label'))}" value="${escHtml(f.label || '')}">
            <select class="pool-field-type">
                <option value="string" ${f.type === 'string' ? 'selected' : ''}>string</option>
                <option value="number" ${f.type === 'number' ? 'selected' : ''}>number</option>
                <option value="bool" ${f.type === 'bool' ? 'selected' : ''}>bool</option>
                <option value="tags" ${f.type === 'tags' ? 'selected' : ''}>tags</option>
            </select>
            <label class="pool-field-required" title="${escHtml(i18n.t('pool.fields.required_title'))}"><input type="checkbox" class="pool-field-required-cb" ${f.required ? 'checked' : ''}> ${escHtml(i18n.t('pool.fields.required'))}</label>
            <button type="button" class="btn btn-sm btn-danger pool-field-del">×</button>
        </div>
    `).join(''));
}

function readPoolFieldsFromForm() {
    const validTypes = ['string', 'number', 'bool', 'tags'];
    const out = [];
    $('#pool-fields-list .pool-field-row').each(function () {
        const key = $(this).find('.pool-field-key').val().trim();
        const label = $(this).find('.pool-field-label').val().trim();
        const type = $(this).find('.pool-field-type').val() || 'string';
        const required = $(this).find('.pool-field-required-cb').is(':checked');
        if (!key) return;
        if (!validTypes.includes(type)) return;
        out.push({ key, label, type, required });
    });
    return out;
}

function snapshotPoolFieldsFromForm() {
    // Used at re-render time (Add field / Del field). Keeps EVERY row, even
    // empty ones, so a user mid-typing doesn't lose their work when the list
    // is rebuilt. The submit-time `readPoolFieldsFromForm` still drops
    // blanks before they hit the API.
    const out = [];
    $('#pool-fields-list .pool-field-row').each(function () {
        out.push({
            key: $(this).find('.pool-field-key').val(),
            label: $(this).find('.pool-field-label').val(),
            type: $(this).find('.pool-field-type').val(),
            required: $(this).find('.pool-field-required-cb').is(':checked'),
        });
    });
    return out;
}

let editingPoolFields = [];

// === Endpoint manager ===

async function openEndpointModal(poolId, poolName) {
    currentEndpointPoolId = poolId;
    currentEndpointId = null;
    $('#endpoint-modal-title').text(i18n.tf('endpoint.title_for', {name: poolName}));
    $('#endpoint-edit-pane').hide();
    await refreshEndpointList();
    $('#endpoint-modal').addClass('active');
}

async function refreshEndpointList() {
    const eps = await API.listEndpoints(currentEndpointPoolId);
    const items = [
        { id: 'default', name: i18n.t('endpoint.default_no_filter'), description: i18n.t('endpoint.default_no_filter_desc'), filter_expression: '', default_top_k: 5, builtin: true },
        ...eps,
    ];
    const $list = $('#endpoint-list');
    $list.html(items.map(e => `
        <div class="endpoint-item ${e.id === currentEndpointId ? 'active' : ''}" data-id="${e.id}">
            <div class="endpoint-item-name">${escHtml(e.name)}${e.builtin ? ` <span class="endpoint-builtin-tag">${escHtml(i18n.t('endpoint.builtin_tag'))}</span>` : ''}</div>
            <div class="endpoint-item-id">
                <code class="endpoint-id-code" title="${escHtml(i18n.t('endpoint.id_code_title'))}">${escHtml(e.id)}</code>
                <button class="endpoint-id-copy" type="button" data-id="${escHtml(e.id)}" title="${escHtml(i18n.t('endpoint.copy_id_title'))}">⧉</button>
            </div>
            <div class="endpoint-item-meta">${e.filter_expression ? `<code>${escHtml(e.filter_expression.slice(0, 80))}${e.filter_expression.length > 80 ? '…' : ''}</code>` : `<span class="form-kq-hint">${escHtml(i18n.t('endpoint.no_filter'))}</span>`}</div>
        </div>
    `).join(''));
    loadPoolEndpointCount(currentEndpointPoolId);
}

async function selectEndpoint(epId) {
    currentEndpointId = epId;
    $('.endpoint-item').removeClass('active');
    $(`.endpoint-item[data-id="${epId}"]`).addClass('active');
    if (epId === 'default') {
        $('#endpoint-edit-pane').hide();
        return;
    }
    try {
        const eps = await API.listEndpoints(currentEndpointPoolId);
        const ep = eps.find(e => e.id === epId);
        if (!ep) return;
        $('#endpoint-id').val(ep.id);
        $('#endpoint-id-readonly').text(ep.id).show();
        $('#endpoint-id-row').show();
        $('#endpoint-name').val(ep.name);
        $('#endpoint-description').val(ep.description || '');
        $('#endpoint-topk').val(ep.default_top_k || 5);
        $('#endpoint-filter').val(ep.filter_expression || '');
        $('#endpoint-delete').show();
        $('#endpoint-edit-pane').show();
        validateFilterLive();
    } catch (e) {
        showToast(e.message, 'error');
    }
}

function startNewEndpoint() {
    currentEndpointId = '';
    $('#endpoint-id').val('');
    $('#endpoint-id-row').hide();
    $('#endpoint-name').val('');
    $('#endpoint-description').val('');
    $('#endpoint-topk').val(5);
    $('#endpoint-filter').val('');
    $('#endpoint-delete').hide();
    $('.endpoint-item').removeClass('active');
    $('#endpoint-edit-pane').show();
    $('#endpoint-name').focus();
    $('#endpoint-filter-status').text('').removeClass('endpoint-filter-status-ok endpoint-filter-status-err');
}

function validateFilterLive() {
    clearTimeout(endpointFilterDebounce);
    endpointFilterDebounce = setTimeout(async () => {
        const expr = $('#endpoint-filter').val();
        const $status = $('#endpoint-filter-status');
        if (!expr.trim()) {
            $status.html(escHtml(i18n.t('endpoint.filter.no_filter_status')))
                   .removeClass('endpoint-filter-status-err').addClass('endpoint-filter-status-ok');
            return;
        }
        try {
            const r = await API.validateFilterExpression(currentEndpointPoolId, expr);
            if (!r.ok) {
                $status.text('✗ ' + r.error)
                       .removeClass('endpoint-filter-status-ok').addClass('endpoint-filter-status-err');
                return;
            }
            const lines = [escHtml(i18n.t('endpoint.filter.valid'))];
            if (r.placeholders && r.placeholders.length) {
                const chips = r.placeholders.map(p => `<code>{{${escHtml(p)}}}</code>`).join(', ');
                lines.push(i18n.tf('endpoint.filter.placeholders_html', {chips: chips}));
            }
            if (r.pushdown_ok) {
                lines.push(`<span class="endpoint-pushdown-ok">${escHtml(i18n.t('endpoint.filter.pushdown_ok'))}</span>`);
            } else if (r.pushdown_reason) {
                lines.push(`<span class="endpoint-pushdown-fallback">${escHtml(i18n.tf('endpoint.filter.pushdown_fallback', {reason: r.pushdown_reason}))}</span>`);
            }
            $status.html(lines.join('<br>'))
                   .removeClass('endpoint-filter-status-err').addClass('endpoint-filter-status-ok');
        } catch (e) { /* silent */ }
    }, 250);
}

async function saveEndpoint() {
    const name = $('#endpoint-name').val().trim();
    if (!name) {
        showToast(i18n.t('endpoint.name_required'), 'warning');
        return;
    }
    const payload = {
        name,
        description: $('#endpoint-description').val().trim(),
        filter_expression: $('#endpoint-filter').val(),
        default_top_k: parseInt($('#endpoint-topk').val(), 10) || 5,
    };
    const id = $('#endpoint-id').val();
    try {
        let saved;
        if (id) {
            saved = await API.updateEndpoint(currentEndpointPoolId, id, payload);
        } else {
            saved = await API.createEndpoint(currentEndpointPoolId, payload);
        }
        currentEndpointId = saved.id;
        await refreshEndpointList();
        await selectEndpoint(saved.id);
        showToast(i18n.t('endpoint.saved'), 'success');
    } catch (e) {
        showToast(i18n.tf('endpoint.save_failed', {msg: (e.message || e)}), 'error');
    }
}

async function deleteEndpointConfirm() {
    const id = $('#endpoint-id').val();
    if (!id) return;
    if (!await showConfirm(i18n.t('endpoint.confirm_delete'))) return;
    try {
        await API.deleteEndpoint(currentEndpointPoolId, id);
        currentEndpointId = null;
        $('#endpoint-edit-pane').hide();
        await refreshEndpointList();
    } catch (e) {
        showToast(e.message, 'error');
    }
}

$(function () {
    loadPools();

    // Re-render dynamic UI on language change.
    document.addEventListener('oxysourcing:lang-change', function () {
        loadPools();
        if ($('#endpoint-modal').hasClass('active') && currentEndpointPoolId) {
            refreshEndpointList();
        }
        if ($('#autopilot-modal').hasClass('active') && typeof autopilotPoolId !== 'undefined' && autopilotPoolId) {
            loadAutopilot(autopilotPoolId);
        }
        // Re-render the editing fields list (preserves typed-in state).
        if ($('#pool-modal').hasClass('active')) {
            const snap = snapshotPoolFieldsFromForm();
            renderPoolFieldsList(snap);
        }
    });

    $('#btn-new-pool').on('click', () => {
        $('#pool-name').val('');
        $('#pool-vector-backend').val('vearch');
        $('#pool-embedding-backend').val('triton');
        $('#pool-embedding-model').val('');
        // Embedding Model field is only meaningful for OpenAI — Triton's
        // model is fixed by the service URL, so the input is hidden until
        // the user actually picks OpenAI.
        $('#pool-embedding-model-row').toggle($('#pool-embedding-backend').val() === 'openai');
        editingPoolFields = [];
        renderPoolFieldsList(editingPoolFields);
        $('#pool-modal').addClass('active');
    });
    $('#pool-modal-close, #pool-cancel').on('click', () => $('#pool-modal').removeClass('active'));

    // Toggle the model input visibility based on the embedding backend.
    // Triton's model is fixed by its service URL (no per-pool override
    // possible); only OpenAI accepts a model name on the request.
    $('#pool-embedding-backend').on('change', function () {
        $('#pool-embedding-model-row').toggle($(this).val() === 'openai');
    });

    $('#pool-field-add').on('click', () => {
        // Pull DOM state into the array first — otherwise re-rendering the
        // list would wipe whatever the user has already typed into the
        // existing rows.
        editingPoolFields = snapshotPoolFieldsFromForm();
        editingPoolFields.push({ key: '', label: '', type: 'string', required: false });
        renderPoolFieldsList(editingPoolFields);
    });
    $('#pool-fields-list').on('click', '.pool-field-del', function () {
        const idx = $(this).closest('.pool-field-row').data('idx');
        editingPoolFields = snapshotPoolFieldsFromForm();
        editingPoolFields.splice(idx, 1);
        renderPoolFieldsList(editingPoolFields);
    });

    $('#pool-form').on('submit', async function (e) {
        e.preventDefault();
        const name = $('#pool-name').val().trim();
        if (!name) return;
        // Disable the submit button while the create call is in flight to
        // block double-submission.
        const $btn = $(this).find('button[type="submit"]').first();
        const orig = $btn.length ? $btn.text() : '';
        if ($btn.length) $btn.prop('disabled', true).text(window.i18n ? window.i18n.t('generic.saving') || orig : orig);
        try {
            const pool = await API.createPool({
                name,
                vector_backend: $('#pool-vector-backend').val(),
                embedding_backend: $('#pool-embedding-backend').val(),
                embedding_model: $('#pool-embedding-model').val().trim(),
                custom_fields: readPoolFieldsFromForm(),
            });
            setPoolId(pool.id);
            $('#pool-modal').removeClass('active');
            loadPools();
            initPoolSelector();
        } catch (e) {
            showToast(e.message, 'error');
        } finally {
            if ($btn.length) $btn.prop('disabled', false).text(orig);
        }
    });

    $('#pool-list').on('click', '.btn-pool-select', function () {
        setPoolId($(this).data('id'));
        location.reload();
    });

    // Click-to-copy on the Pool ID line. Falls back to a
    // text-area copy if the Clipboard API isn't available.
    $('#pool-list').on('click', '.pool-card-id', async function (e) {
        e.stopPropagation();
        const pid = $(this).attr('data-pool-id');
        if (!pid) return;
        try {
            await copyText(pid);
            const t = window.i18n ? window.i18n.t.bind(window.i18n) : (k) => k;
            showToast(t('common.copied') || 'Copied!', 'success', 1500);
        } catch (err) {
            showToast(err.message || 'Copy failed', 'error');
        }
    });

    $('#pool-list').on('click', '.btn-pool-delete', async function () {
        const id = $(this).data('id');
        if (!await showConfirm(i18n.t('pool.confirm_delete'))) return;
        await API.deletePool(id);
        if (getPoolId() === id) {
            localStorage.removeItem('oxysourcing_pool_id');
        }
        loadPools();
        initPoolSelector();
    });

    $('#pool-list').on('click', '.btn-pool-endpoints', function () {
        openEndpointModal($(this).data('id'), $(this).data('name'));
    });

    // Endpoint modal wiring
    $('#endpoint-modal-close').on('click', () => $('#endpoint-modal').removeClass('active'));
    $('#endpoint-list').on('click', '.endpoint-item', function (e) {
        // Don't open the edit pane when the user is just clicking the copy button.
        if ($(e.target).closest('.endpoint-id-copy').length) return;
        selectEndpoint($(this).data('id'));
    });
    $('#endpoint-list').on('click', '.endpoint-id-copy', async function (e) {
        e.stopPropagation();
        const id = $(this).data('id');
        try {
            await copyText(String(id));
            showToast(i18n.tf('endpoint.copied_id', {id: id}), 'success');
        } catch (err) {
            showToast(i18n.tf('endpoint.copy_failed', {id: id}), 'info');
        }
    });
    $('#endpoint-id-copy-pane').on('click', async function () {
        const id = $('#endpoint-id-readonly').text();
        if (!id) return;
        try {
            await copyText(id);
            showToast(i18n.tf('endpoint.copied_id', {id: id}), 'success');
        } catch (err) {
            showToast(i18n.tf('endpoint.copy_failed', {id: id}), 'info');
        }
    });
    $('#endpoint-new').on('click', startNewEndpoint);
    $('#endpoint-cancel').on('click', () => { $('#endpoint-edit-pane').hide(); });
    $('#endpoint-save').on('click', saveEndpoint);
    $('#endpoint-delete').on('click', deleteEndpointConfirm);
    $('#endpoint-filter').on('input', validateFilterLive);

    // ---- Auto-pilot modal (L4) ----
    let autopilotPoolId = null;

    $('#pool-list').on('click', '.btn-pool-autopilot', function () {
        autopilotPoolId = $(this).data('id');
        const poolName = $(this).data('name');
        $('#autopilot-modal-title').text(i18n.tf('autopilot.title_for', {name: poolName}));
        $('#autopilot-modal').addClass('active');
        loadAutopilot(autopilotPoolId);
    });
    $('#autopilot-modal-close, #autopilot-cancel').on('click', () => {
        $('#autopilot-modal').removeClass('active');
    });

    async function loadAutopilot(poolId) {
        // Pull config + recent runs + KPI history + brief in parallel.
        try {
            const [config, runs, kpi, brief] = await Promise.all([
                API.request('GET', `/api/pools/${poolId}/autopilot`),
                API.request('GET', `/api/pools/${poolId}/autopilot/runs?limit=20`),
                API.request('GET', `/api/pools/${poolId}/autopilot/kpi_history?since_hours=168`),
                API.request('GET', `/api/pools/${poolId}/autopilot/brief?since_hours=24`),
            ]);
            populateAutopilotForm(config);
            renderAutopilotRuns(runs.runs || []);
            renderAutopilotKpiChart(kpi.snapshots || []);
            renderAutopilotBrief(brief);
        } catch (e) {
            showToast(i18n.tf('autopilot.failed_to_load', {msg: (e.message || e)}), 'error');
        }
    }

    function populateAutopilotForm(c) {
        const r = c.rules || {};
        const stages = c.stages || {};
        $('#autopilot-enabled').prop('checked', !!c.enabled);
        $('#autopilot-recall').val(r.weighted_recall_at_n_below ?? 0.85);
        $('#autopilot-fp').val(r.weighted_fp_rate_above ?? 0.15);
        $('#autopilot-drift').val(r.drift_weighted_coverage_below ?? 0.6);
        $('#autopilot-consec').val(r.breach_consecutive_n ?? 2);
        $('#autopilot-snap-interval').val(c.snapshot_interval_min ?? 60);
        $('#autopilot-pipeline-gap').val(c.min_pipeline_gap_min ?? 360);
        $('#autopilot-circuit-failures').val(c.circuit_consecutive_failures ?? 3);
        $('#autopilot-circuit-cooldown').val(c.circuit_cooldown_min ?? 720);
        const m = (stages.mining || {});
        const o = (stages.optimizer_dry_run || {});
        $('#autopilot-stage-mining').prop('checked', m.enabled !== false);
        $('#autopilot-stage-mining-llm').prop('checked', !!m.use_llm);
        $('#autopilot-stage-optimizer').prop('checked', o.enabled !== false);
        // Notifications: webhooks live in c.notifications.webhooks
        currentWebhooks = ((c.notifications || {}).webhooks || []).slice();
        renderAutopilotWebhooks();
        $('#autopilot-auto-eval').prop('checked', !!((c.notifications || {}).auto_eval_after_approval));
    }

    // Per-pool draft of the webhook list. Saved alongside the rest of
    // the autopilot config when the user clicks Save.
    let currentWebhooks = [];

    function renderAutopilotWebhooks() {
        const $list = $('#autopilot-webhooks');
        if (!currentWebhooks.length) {
            $list.html(`<div class="form-kq-hint">${escHtml(i18n.t('autopilot.webhook_empty'))}</div>`);
            return;
        }
        $list.html(currentWebhooks.map((w, i) => {
            const events = (w.events || ['breach']).join(', ');
            return `
                <div class="autopilot-webhook-row" data-idx="${i}">
                    <span class="autopilot-webhook-format">${escHtml((w.format || 'generic').toUpperCase())}</span>
                    <div class="autopilot-webhook-info">
                        <div class="autopilot-webhook-name">${escHtml(w.name || w.url)}</div>
                        <div class="autopilot-webhook-url"><code>${escHtml((w.url || '').slice(0, 80))}${w.url && w.url.length > 80 ? '…' : ''}</code></div>
                        <div class="autopilot-webhook-events">${escHtml(i18n.t('autopilot.webhook_events_label'))} ${escHtml(events)}</div>
                    </div>
                    <div class="autopilot-webhook-actions">
                        <button type="button" class="btn btn-sm autopilot-webhook-test" data-idx="${i}">${escHtml(i18n.t('autopilot.webhook_test'))}</button>
                        <button type="button" class="btn btn-sm btn-danger autopilot-webhook-remove" data-idx="${i}">${escHtml(i18n.t('autopilot.webhook_remove'))}</button>
                    </div>
                </div>
            `;
        }).join(''));
    }

    function readAutopilotForm() {
        return {
            enabled: $('#autopilot-enabled').is(':checked'),
            rules: {
                weighted_recall_at_n_below: parseFloat($('#autopilot-recall').val()),
                weighted_fp_rate_above: parseFloat($('#autopilot-fp').val()),
                drift_weighted_coverage_below: parseFloat($('#autopilot-drift').val()),
                breach_consecutive_n: parseInt($('#autopilot-consec').val(), 10) || 2,
            },
            snapshot_interval_min: parseInt($('#autopilot-snap-interval').val(), 10) || 60,
            min_pipeline_gap_min: parseInt($('#autopilot-pipeline-gap').val(), 10) || 360,
            circuit_consecutive_failures: parseInt($('#autopilot-circuit-failures').val(), 10) || 3,
            circuit_cooldown_min: parseInt($('#autopilot-circuit-cooldown').val(), 10) || 720,
            stages: {
                mining: {
                    enabled: $('#autopilot-stage-mining').is(':checked'),
                    use_llm: $('#autopilot-stage-mining-llm').is(':checked'),
                    window_days: 7,
                    limit: 5000,
                },
                optimizer_dry_run: {
                    enabled: $('#autopilot-stage-optimizer').is(':checked'),
                    top_n: 5,
                    max_iterations: 2,
                    targets_per_iter: 3,
                    goal_recall: 0.9,
                },
            },
            notifications: {
                webhooks: currentWebhooks.slice(),
                auto_eval_after_approval: $('#autopilot-auto-eval').is(':checked'),
            },
        };
    }

    $('#autopilot-save').on('click', async function () {
        if (!autopilotPoolId) return;
        const $btn = $(this).prop('disabled', true).text(i18n.t('autopilot.btn.saving'));
        try {
            await API.request('PUT', `/api/pools/${autopilotPoolId}/autopilot`, readAutopilotForm());
            showToast(i18n.t('autopilot.toast.config_saved'), 'success');
        } catch (e) {
            showToast(e.message || String(e), 'error');
        } finally {
            $btn.prop('disabled', false).text(i18n.t('autopilot.save_config'));
        }
    });

    $('#autopilot-tick-now').on('click', async function () {
        if (!autopilotPoolId) return;
        const $btn = $(this).prop('disabled', true).text(i18n.t('autopilot.btn.ticking'));
        try {
            const out = await API.request('POST', `/api/pools/${autopilotPoolId}/autopilot/tick`, {});
            const reason = out.skip_reason || (out.pipeline_run ? i18n.t('autopilot.toast.tick_pipeline_triggered') : i18n.t('autopilot.toast.tick_no_action'));
            showToast(i18n.tf('autopilot.toast.tick_prefix', {reason: reason}), out.pipeline_run ? 'success' : 'info');
            await loadAutopilot(autopilotPoolId);
        } catch (e) {
            showToast(e.message || String(e), 'error');
        } finally {
            $btn.prop('disabled', false).text(i18n.t('autopilot.tick_now'));
        }
    });

    $('#autopilot-pipeline-now').on('click', async function () {
        if (!autopilotPoolId) return;
        if (!await showConfirm(i18n.t('autopilot.confirm_force_run'))) return;
        const $btn = $(this).prop('disabled', true).text(i18n.t('autopilot.btn.running'));
        try {
            const run = await API.request('POST', `/api/pools/${autopilotPoolId}/autopilot/run_pipeline`, {});
            showToast(i18n.tf('autopilot.toast.pipeline_status', {status: run.status}), run.status === 'completed' ? 'success' : 'warning');
            await loadAutopilot(autopilotPoolId);
        } catch (e) {
            showToast(e.message || String(e), 'error');
        } finally {
            $btn.prop('disabled', false).text(i18n.t('autopilot.pipeline_now'));
        }
    });

    $('#autopilot-runs-refresh').on('click', () => loadAutopilot(autopilotPoolId));

    // ===== Webhook config (autopilot modal) =====
    $('#autopilot-webhook-add').on('click', function () {
        const name = ($('#autopilot-webhook-name').val() || '').trim();
        const url = ($('#autopilot-webhook-url').val() || '').trim();
        const fmt = $('#autopilot-webhook-format').val() || 'generic';
        if (!url) {
            showToast(i18n.t('autopilot.webhook_url_required'), 'warning');
            return;
        }
        if (!/^https?:\/\//.test(url)) {
            showToast(i18n.t('autopilot.webhook_url_invalid'), 'warning');
            return;
        }
        currentWebhooks.push({
            name: name || url,
            url,
            format: fmt,
            // Default subscriptions: breach + circuit_broken cover the
            // "things went wrong" cases that should always page someone.
            // pipeline_succeeded is opt-in (it's noise for most teams).
            events: ['breach', 'circuit_broken'],
        });
        $('#autopilot-webhook-name').val('');
        $('#autopilot-webhook-url').val('');
        renderAutopilotWebhooks();
        showToast(i18n.t('autopilot.webhook_added'), 'info');
    });
    $(document).on('click', '.autopilot-webhook-remove', function () {
        const idx = parseInt($(this).data('idx'), 10);
        if (isNaN(idx)) return;
        currentWebhooks.splice(idx, 1);
        renderAutopilotWebhooks();
    });
    $(document).on('click', '.autopilot-webhook-test', async function () {
        const idx = parseInt($(this).data('idx'), 10);
        const w = currentWebhooks[idx];
        if (!w) return;
        const $btn = $(this).prop('disabled', true).text(i18n.t('autopilot.webhook_testing'));
        try {
            const resp = await API.request('POST', `/api/pools/${autopilotPoolId}/autopilot/test_webhook`, {
                name: w.name, url: w.url, format: w.format,
            });
            const r = (resp.results || [])[0] || {};
            if (r.ok) {
                showToast(i18n.tf('autopilot.webhook_test_ok', { code: r.status_code }), 'success');
            } else {
                showToast(i18n.tf('autopilot.webhook_test_fail', { err: (r.error || r.status_code || 'unknown') }), 'error');
            }
        } catch (e) {
            showToast(i18n.tf('autopilot.webhook_test_fail', { err: e.message || e }), 'error');
        } finally {
            $btn.prop('disabled', false).text(i18n.t('autopilot.webhook_test'));
        }
    });

    function renderAutopilotRuns(runs) {
        if (!runs.length) {
            $('#autopilot-runs-list').html(`<div class="empty-state" style="font-size:12px;">${escHtml(i18n.t('autopilot.no_runs'))}</div>`);
            return;
        }
        const html = runs.slice(0, 10).map(r => {
            const cls = r.status === 'completed' ? 'ap-run-ok'
                : r.status === 'failed' ? 'ap-run-err'
                : r.status === 'circuit_broken' ? 'ap-run-broken'
                : 'ap-run-running';
            const stages = (r.stages || []).map(s => {
                const ok = s.ok ? '✓' : '✗';
                let summary = '';
                if (s.name === 'mining' && s.summary) {
                    summary = i18n.tf('autopilot.run.mining_summary', {cand: s.summary.new_candidates || 0, clusters: s.summary.groups || 0});
                } else if (s.name === 'optimizer_dry_run' && s.summary) {
                    summary = i18n.tf('autopilot.run.optimizer_summary', {diagnosed: s.summary.diagnosed || 0, proposed: s.summary.proposed || 0});
                }
                return `<span class="ap-stage ${s.ok ? 'ap-stage-ok' : 'ap-stage-err'}">${ok} ${escHtml(s.name)} <span class="ap-stage-sub">${escHtml(summary)}</span></span>`;
            }).join('');
            const triggerStr = r.trigger === 'kpi_breach'
                ? (r.trigger_detail && r.trigger_detail.breaches
                    ? i18n.tf('autopilot.run.trigger_breach', {rules: (r.trigger_detail.breaches || []).map(b => b.rule).join(', ')})
                    : i18n.t('autopilot.run.trigger_kpi_breach'))
                : r.trigger || i18n.t('autopilot.run.trigger_unknown');
            return `<div class="ap-run-row ${cls}">
                <div class="ap-run-head">
                    <span class="ap-run-status">${escHtml(r.status || '?')}</span>
                    <span class="ap-run-trigger">${escHtml(triggerStr)}</span>
                    <span class="ap-run-time">${fmtTime(r.started_at)}</span>
                </div>
                <div class="ap-run-stages">${stages || `<span class="form-kq-hint">${escHtml(i18n.t('autopilot.run.no_stages'))}</span>`}</div>
                ${r.error ? `<div class="ap-run-err">${escHtml(r.error)}</div>` : ''}
            </div>`;
        }).join('');
        $('#autopilot-runs-list').html(html);
    }

    function renderAutopilotKpiChart(snapshots) {
        const $box = $('#autopilot-kpi-chart');
        if (!snapshots.length) {
            $box.html(`<div class="form-kq-hint">${escHtml(i18n.t('autopilot.no_kpis'))}</div>`);
            return;
        }
        const fmt = v => v == null ? '—' : (v * 100).toFixed(1) + '%';
        const recent = snapshots.slice(-12);
        const rows = recent.map(s => `
            <div class="ap-kpi-row">
                <div class="ap-kpi-time">${fmtTime(s.timestamp)}</div>
                <div class="ap-kpi-cell" title="${escHtml(i18n.t('autopilot.kpi.title_recall'))}">${fmt(s.weighted_recall_at_n)}</div>
                <div class="ap-kpi-cell" title="${escHtml(i18n.t('autopilot.kpi.title_fp'))}">${fmt(s.weighted_fp_rate)}</div>
                <div class="ap-kpi-cell" title="${escHtml(i18n.t('autopilot.kpi.title_drift'))}">${fmt(s.drift_weighted_coverage)}</div>
            </div>
        `).join('');
        $box.html(`
            <div class="ap-kpi-head">
                <div class="ap-kpi-time-col">${escHtml(i18n.t('autopilot.kpi.col_time'))}</div>
                <div class="ap-kpi-cell">${escHtml(i18n.t('autopilot.kpi.col_recall'))}</div>
                <div class="ap-kpi-cell">${escHtml(i18n.t('autopilot.kpi.col_fp'))}</div>
                <div class="ap-kpi-cell">${escHtml(i18n.t('autopilot.kpi.col_drift'))}</div>
            </div>
            ${rows}
            <div class="form-kq-hint">${escHtml(i18n.tf('autopilot.kpi.showing_n', {recent: recent.length, total: snapshots.length}))}</div>
        `);
    }

    function renderAutopilotBrief(brief) {
        const $box = $('#autopilot-brief');
        if (!brief.config_enabled) {
            $box.html(`<div class="form-kq-hint">${escHtml(i18n.t('autopilot.disabled_brief'))}</div>`);
            return;
        }
        const k = brief.latest_kpis || {};
        const d = brief.kpi_deltas_in_window || {};
        function delta(v) {
            if (v == null) return '';
            const cls = v > 0 ? 'ap-delta-up' : (v < 0 ? 'ap-delta-down' : '');
            const sign = v > 0 ? '+' : '';
            return `<span class="${cls}">${sign}${(v * 100).toFixed(2)}pp</span>`;
        }
        const fmt = v => v == null ? '—' : (v * 100).toFixed(1) + '%';
        const breaches = brief.active_breaches || [];
        const breachChips = breaches.map(b => `<code>${escHtml(b.rule)}</code> (${(b.latest != null ? (b.latest * 100).toFixed(1) + '%' : '—')} vs ${(b.threshold * 100).toFixed(1)}%)`).join(', ');
        $box.html(`
            <div class="ap-brief-row">
                <div><span class="ap-brief-label">${escHtml(i18n.t('autopilot.brief.latest_recall'))}</span> ${fmt(k.weighted_recall_at_n)} ${delta(d.weighted_recall_at_n)}</div>
                <div><span class="ap-brief-label">${escHtml(i18n.t('autopilot.brief.latest_fp'))}</span> ${fmt(k.weighted_fp_rate)} ${delta(d.weighted_fp_rate)}</div>
                <div><span class="ap-brief-label">${escHtml(i18n.t('autopilot.brief.drift_cov'))}</span> ${fmt(k.drift_weighted_coverage)} ${delta(d.drift_weighted_coverage)}</div>
            </div>
            <div class="ap-brief-row">
                <div><span class="ap-brief-label">${escHtml(i18n.t('autopilot.brief.pending_mine'))}</span> <strong>${brief.pending_mine_candidates_count}</strong></div>
                <div><span class="ap-brief-label">${escHtml(i18n.t('autopilot.brief.pending_patches'))}</span> <strong>${brief.pending_patches_count}</strong></div>
            </div>
            ${breaches.length
                ? `<div class="ap-brief-breach">${i18n.tf('autopilot.brief.active_breaches_html', {chips: breachChips})}</div>`
                : ''}
        `);
    }
});
