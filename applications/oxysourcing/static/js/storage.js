// === Storage page ===
// Visualizes the physical storage backing the active pool: the Vearch space
// (vector backend) plus the Elasticsearch indices (metadata backend), and
// counts. Pulls from /api/pools/{id}/storage.

let partitionsChart = null;

function fmtBytes(n) {
    if (n == null) return '—';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
    return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function fmtNum(n) {
    if (n == null) return '—';
    return Number(n).toLocaleString();
}

async function loadStorage() {
    const pid = getPoolId();
    if (!pid) {
        $('#storage-pane').hide();
        $('#storage-empty').show();
        return;
    }
    $('#storage-empty').hide();
    $('#storage-loading').show();
    try {
        const data = await API.getPoolStorage(pid);
        renderStorage(data);
        $('#storage-pane').show();
    } catch (e) {
        showToast(i18n.tf('storage.failed_to_load', {err: e.message || e}), 'error');
    } finally {
        $('#storage-loading').hide();
    }
}

function renderStorage(data) {
    const pool = data.pool || {};
    const counts = data.counts || {};
    const v = data.vector_storage || {};
    const d = data.data_storage || {};

    // Header summary
    $('#storage-pool-name').text(pool.name || '—');
    const cfCount = (pool.custom_fields && pool.custom_fields.length) || 0;
    const customStr = cfCount
        ? (cfCount === 1 ? i18n.tf('storage.custom_fields_n', {n: cfCount}) : i18n.tf('storage.custom_fields_n_plural', {n: cfCount}))
        : i18n.t('storage.no_custom_fields');
    $('#storage-pool-meta').html(`
        <span class="tag">${escHtml(pool.vector_backend || '?')}</span>
        <span class="tag">${escHtml(pool.embedding_backend || '?')}</span>
        <span class="storage-pool-model">${escHtml(pool.embedding_model || '')}</span>
        <span class="form-kq-hint">· ${customStr}</span>
        <span class="storage-pool-id">id: <code>${escHtml(pool.id || '')}</code></span>
    `);

    $('#storage-m-resources').text(fmtNum(counts.resources));
    $('#storage-m-descriptors').text(fmtNum(counts.descriptors));
    $('#storage-m-queries').text(fmtNum(counts.test_queries));
    $('#storage-m-vectors').text(fmtNum(v.total_vectors));

    renderVectorBackend(v);
    renderDataBackend(d);
}

function renderVectorBackend(v) {
    const $card = $('#storage-vector-card');
    if (!v || !v.backend) {
        $card.html(`<div class="form-kq-hint">${escHtml(i18n.t('storage.no_vector_info'))}</div>`);
        return;
    }
    if (v.backend === 'vearch') {
        const errs = (v.errors || []).filter(Boolean);
        $card.html(`
            <div class="storage-grid-2">
                <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_backend'))}</div><div class="storage-kv-value">Vearch</div></div>
                <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_vector_dim'))}</div><div class="storage-kv-value">${fmtNum(v.dim)}</div></div>
                <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_db_name'))}</div><div class="storage-kv-value"><code>${escHtml(v.db_name || '')}</code></div></div>
                <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_space_name'))}</div><div class="storage-kv-value"><code>${escHtml(v.space_name || '')}</code></div></div>
                <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_master_url'))}</div><div class="storage-kv-value">${escHtml(v.master_url || '')}</div></div>
                <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_router_url'))}</div><div class="storage-kv-value">${escHtml(v.router_url || '')}</div></div>
                <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_partitions'))}</div><div class="storage-kv-value">${fmtNum(v.partition_num)}</div></div>
                <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_replicas'))}</div><div class="storage-kv-value">${fmtNum(v.replica_num)}</div></div>
                <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_total_docs'))}</div><div class="storage-kv-value">${fmtNum(v.total_vectors)}</div></div>
            </div>
            ${v.engine ? `<div class="storage-kv-block">
                <div class="storage-kv-label">${escHtml(i18n.t('storage.kv_engine'))}</div>
                <div class="storage-kv-block-content">
                    <span class="storage-pill">retrieval: <code>${escHtml(v.engine.retrieval_type || '?')}</code></span>
                    <span class="storage-pill">id: <code>${escHtml(v.engine.id_type || '?')}</code></span>
                    ${v.engine.index_size ? `<span class="storage-pill">index_size: <code>${escHtml(String(v.engine.index_size))}</code></span>` : ''}
                    ${v.engine.retrieval_param ? `<span class="storage-pill">metric: <code>${escHtml(v.engine.retrieval_param.metric_type || '?')}</code></span>` : ''}
                </div>
            </div>` : ''}
            ${v.partitions && v.partitions.length ? `<div class="storage-partitions">
                <div class="storage-section-subtitle">${escHtml(i18n.t('storage.partitions_section'))}</div>
                <table class="storage-table">
                    <thead><tr><th>${escHtml(i18n.t('storage.col_id'))}</th><th>${escHtml(i18n.t('storage.col_docs'))}</th><th>${escHtml(i18n.t('storage.col_size'))}</th><th>${escHtml(i18n.t('storage.col_status'))}</th><th>${escHtml(i18n.t('storage.col_leader'))}</th><th>${escHtml(i18n.t('storage.col_replicas'))}</th></tr></thead>
                    <tbody>${v.partitions.map(p => `
                        <tr>
                            <td><code>${escHtml(String(p.partition_id ?? ''))}</code></td>
                            <td>${fmtNum(p.doc_num)}</td>
                            <td>${p.size != null ? fmtBytes(p.size) : '—'}</td>
                            <td>${escHtml(String(p.status ?? '—'))}</td>
                            <td><code>${escHtml(String(p.leader ?? '—'))}</code></td>
                            <td>${(p.replicas || []).length || '—'}</td>
                        </tr>
                    `).join('')}</tbody>
                </table>
            </div>` : ''}
            ${errs.length ? `<div class="storage-errors">${errs.map(e => `<div class="storage-error">${escHtml(e)}</div>`).join('')}</div>` : ''}
        `);
        // Partition chart
        const partitions = (v.partitions || []).filter(p => p.doc_num != null);
        if (partitions.length) {
            $('#storage-charts').show();
            renderPartitionChart(partitions);
        } else {
            $('#storage-charts').hide();
        }
        // Raw payload
        if (v.raw) {
            $('#storage-vector-raw-wrap').show();
            $('#storage-vector-raw').text(JSON.stringify(v.raw, null, 2));
        } else {
            $('#storage-vector-raw-wrap').hide();
        }
    } else {
        $card.html(`<div class="form-kq-hint">${escHtml(i18n.tf('storage.unknown_backend', {name: v.backend}))}</div>`);
        $('#storage-charts').hide();
        $('#storage-vector-raw-wrap').hide();
    }
}

function renderPartitionChart(partitions) {
    if (!partitionsChart) {
        partitionsChart = echarts.init(document.getElementById('storage-chart-partitions'));
        window.addEventListener('resize', () => partitionsChart && partitionsChart.resize());
    }
    const labels = partitions.map(p => `P${p.partition_id ?? '?'}`);
    const data = partitions.map(p => p.doc_num || 0);
    partitionsChart.setOption({
        grid: { left: 56, right: 16, top: 16, bottom: 28 },
        tooltip: { trigger: 'axis' },
        xAxis: {
            type: 'category',
            data: labels,
            axisLabel: { color: '#a0a0b8', fontSize: 10 },
            axisLine: { lineStyle: { color: '#3a3a5c' } },
        },
        yAxis: {
            type: 'value',
            minInterval: 1,
            axisLabel: { color: '#a0a0b8', fontSize: 10 },
            splitLine: { lineStyle: { color: 'rgba(160,160,184,0.1)' } },
        },
        series: [{
            type: 'bar',
            data,
            itemStyle: { color: '#6c63ff', opacity: 0.85 },
        }],
    }, true);
    setTimeout(() => partitionsChart && partitionsChart.resize(), 50);
}

function renderDataBackend(d) {
    const $card = $('#storage-data-card');
    if (!d) {
        $card.html(`<div class="form-kq-hint">${escHtml(i18n.t('storage.no_data_info'))}</div>`);
        return;
    }
    // ES is the only metadata backend now.
    const idx = d.indices || {};
    $card.html(`
        <div class="storage-grid-2">
            <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_backend'))}</div><div class="storage-kv-value">Elasticsearch</div></div>
            <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_index_prefix'))}</div><div class="storage-kv-value"><code>${escHtml(d.index_prefix || '')}</code></div></div>
            <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_resources_index'))}</div><div class="storage-kv-value"><code>${escHtml(idx.resources || '')}</code></div></div>
            <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_vectors_index'))}</div><div class="storage-kv-value"><code>${escHtml(idx.vectors || '')}</code></div></div>
            <div class="storage-kv"><div class="storage-kv-label">${escHtml(i18n.t('storage.kv_meta_index'))}</div><div class="storage-kv-value"><code>${escHtml(idx.meta || '')}</code></div></div>
        </div>
    `);
}

$(function () {
    waitForPool().then(() => {
        if (!getPoolId()) return;
        loadStorage();
        loadVectors();
    });
    onPoolChange(() => {
        // New pool — reset filters + pagination so the table doesn't show
        // stale rows from the previous pool while the request is in flight.
        vecState.page = 1;
        vecState.search = '';
        vecState.vec_type = '';
        $('#storage-vec-search').val('');
        $('#storage-vec-type').val('');
        loadStorage();
        loadVectors();
    });
    $('#btn-storage-refresh').on('click', () => {
        loadStorage();
        loadVectors();
    });

    // === Vector inspector ===
    let searchDebounce = null;
    $('#storage-vec-search').on('input', function () {
        clearTimeout(searchDebounce);
        const v = $(this).val();
        searchDebounce = setTimeout(() => {
            vecState.search = v.trim();
            vecState.page = 1;
            loadVectors();
        }, 250);
    });
    // Escape clears the filter + reloads the unfiltered list.
    $('#storage-vec-search').on('keydown', function (e) {
        if (e.key !== 'Escape') return;
        if (!$(this).val()) return;
        e.stopPropagation();
        $(this).val('');
        clearTimeout(searchDebounce);
        vecState.search = '';
        vecState.page = 1;
        loadVectors();
    });
    $('#storage-vec-type').on('change', function () {
        vecState.vec_type = $(this).val();
        vecState.page = 1;
        loadVectors();
    });
    $('#storage-vec-include').on('change', function () {
        vecState.include_vector = $(this).is(':checked');
        const show = vecState.include_vector;
        $('.storage-vec-col-preview').toggle(show);
        loadVectors();
    });
    $('#storage-vec-prev').on('click', () => {
        if (vecState.page <= 1) return;
        vecState.page -= 1;
        loadVectors();
    });
    $('#storage-vec-next').on('click', () => {
        const maxPage = Math.max(1, Math.ceil(vecState.total / vecState.page_size));
        if (vecState.page >= maxPage) return;
        vecState.page += 1;
        loadVectors();
    });
    // Click a row to expand and (lazily) load the full vector preview slice
    // even if "Show vector preview" is off.
    $('#storage-vec-tbody').on('click', '.storage-vec-row', function () {
        $(this).toggleClass('expanded');
    });

    document.addEventListener('oxysourcing:lang-change', function () {
        if ($('#storage-pane').is(':visible')) {
            loadStorage();
            loadVectors();
        }
    });
});

const vecState = {
    page: 1,
    page_size: 50,
    total: 0,
    search: '',
    vec_type: '',
    include_vector: false,
    customFields: [],
};

async function loadVectors() {
    const pid = getPoolId();
    if (!pid) {
        $('#storage-vec-tbody').html(`<tr><td colspan="5" class="form-kq-hint">${escHtml(i18n.t('storage.no_pool_short'))}</td></tr>`);
        return;
    }
    try {
        const resp = await API.getPoolVectors(pid, {
            page: vecState.page,
            page_size: vecState.page_size,
            search: vecState.search || undefined,
            vec_type: vecState.vec_type || undefined,
            include_vector: vecState.include_vector,
            vector_preview_dims: 8,
        });
        vecState.total = resp.total || 0;
        vecState.customFields = resp.custom_fields || [];
        renderVectorTableHeader(vecState.customFields);
        renderVectorTable(resp.items || []);
        updateVectorPager(resp);
    } catch (e) {
        $('#storage-vec-tbody').html(`<tr><td colspan="5" class="storage-error">${escHtml(e.message || String(e))}</td></tr>`);
    }
}

function renderVectorTableHeader(customFields) {
    // Rebuild the <thead> so the columns mirror the active pool's schema.
    // Doing it here (rather than in HTML) means switching pools updates the
    // columns automatically — the "no custom fields" pool falls back to the
    // base 5 columns.
    const customCols = (customFields || []).map(f => `
        <th class="col-custom" data-custom-key="${escHtml(f.key)}" title="${escHtml(f.label || f.key)} (${escHtml(f.type)})">
            ${escHtml(f.label || f.key)}
            <span class="storage-vec-col-type">${escHtml(f.type)}</span>
        </th>
    `).join('');
    const previewCol = `<th class="col-vec storage-vec-col-preview" style="display:${vecState.include_vector ? '' : 'none'};">${escHtml(i18n.t('storage.col_vec_preview'))}</th>`;
    $('#storage-vec-table thead').html(`
        <tr>
            <th class="col-vid">${escHtml(i18n.t('storage.col_vid'))}</th>
            <th class="col-resource">${escHtml(i18n.t('storage.col_resource'))}</th>
            <th class="col-type">${escHtml(i18n.t('storage.col_type'))}</th>
            <th class="col-text">${escHtml(i18n.t('storage.col_text'))}</th>
            ${customCols}
            ${previewCol}
        </tr>
    `);
}

function renderCustomCell(value, fieldType) {
    if (value === undefined || value === null || value === '') {
        return '<span class="form-kq-hint">—</span>';
    }
    if (fieldType === 'tags' || Array.isArray(value)) {
        const arr = Array.isArray(value) ? value : [value];
        return arr.map(v => `<span class="storage-vec-custom-tag">${escHtml(String(v))}</span>`).join(' ');
    }
    if (fieldType === 'bool') {
        const truthy = (value === true || value === 'true' || value === 1);
        return `<span class="storage-vec-custom-bool ${truthy ? 'is-true' : 'is-false'}">${truthy ? 'true' : 'false'}</span>`;
    }
    return `<code class="storage-vec-custom-val">${escHtml(String(value))}</code>`;
}

function renderVectorTable(items) {
    const $tbody = $('#storage-vec-tbody');
    const customFields = vecState.customFields || [];
    const colspan = 4 + customFields.length + (vecState.include_vector ? 1 : 0);
    if (!items.length) {
        $tbody.html(`<tr><td colspan="${colspan}" class="form-kq-hint">${escHtml(i18n.t('storage.no_vectors_match'))}</td></tr>`);
        return;
    }
    $tbody.html(items.map(r => {
        const previewCell = vecState.include_vector
            ? `<td class="storage-vec-col-preview col-vec">
                ${r.vector_preview
                    ? `<code class="storage-vec-preview" title="First ${r.vector_preview.length} of ${r.vector_dim} dims">[${r.vector_preview.map(x => Number(x).toFixed(4)).join(', ')}${r.vector_dim > r.vector_preview.length ? ', …' : ''}]</code>
                       <div class="storage-vec-dim-info">dim = ${r.vector_dim}</div>`
                    : (r.vector_error
                        ? `<span class="storage-error-inline">${escHtml(r.vector_error)}</span>`
                        : '<span class="form-kq-hint">—</span>')}
            </td>`
            : '';
        const customCells = customFields.map(f => `
            <td class="col-custom">${renderCustomCell((r.custom || {})[f.key], f.type)}</td>
        `).join('');
        const typeClass = r.vec_type === 'descriptor' ? 'vec-type-desc' : (r.vec_type === 'test_query' ? 'vec-type-tq' : '');
        const detailHref = r.resource_id
            ? `/resources.html?view=detail&id=${encodeURIComponent(r.resource_id)}`
            : null;
        return `
        <tr class="storage-vec-row" data-rid="${escHtml(r.resource_id)}">
            <td class="col-vid"><code>${r.vector_id}</code></td>
            <td class="col-resource">
                ${detailHref ? `<a href="${detailHref}" class="storage-vec-rname" title="${escHtml(i18n.t('storage.detail_link_title'))}">${escHtml(r.resource_name || r.resource_id || '')}</a>` : `<span class="storage-vec-rname">${escHtml(r.resource_name || r.resource_id || '')}</span>`}
                <div class="storage-vec-rid">id: <code>${escHtml(r.resource_id)}</code></div>
            </td>
            <td class="col-type"><span class="storage-vec-type-pill ${typeClass}">${escHtml(r.vec_type || '')}</span></td>
            <td class="col-text"><span class="storage-vec-text">${escHtml(r.text || '')}</span></td>
            ${customCells}
            ${previewCell}
        </tr>`;
    }).join(''));
}

function updateVectorPager(resp) {
    const total = resp.total || 0;
    const page = resp.page || 1;
    const pageSize = resp.page_size || vecState.page_size;
    const start = total === 0 ? 0 : (page - 1) * pageSize + 1;
    const end = Math.min(page * pageSize, total);
    $('#storage-vec-page-info').text(total === 0 ? i18n.t('storage.zero_vectors') : i18n.tf('storage.range_of_total', {start: start.toLocaleString(), end: end.toLocaleString(), total: total.toLocaleString()}));
    const maxPage = Math.max(1, Math.ceil(total / pageSize));
    $('#storage-vec-prev').prop('disabled', page <= 1);
    $('#storage-vec-next').prop('disabled', page >= maxPage);
    const filterParts = [];
    if (vecState.search) filterParts.push(i18n.tf('storage.filter_text_contains', {q: vecState.search}));
    if (vecState.vec_type) filterParts.push(i18n.tf('storage.filter_type_eq', {t: vecState.vec_type}));
    $('#storage-vec-meta').text(filterParts.length ? i18n.tf('storage.filters_label', {parts: filterParts.join(', ')}) : '');
}
