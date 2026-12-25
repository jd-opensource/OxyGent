let activeTag = null;
let currentPage = 1;
let totalResources = 0;
let isLoadingMore = false;
const PAGE_SIZE = 30;
let searchTerm = '';
let _searchDebounce = null;

// View mode
let viewMode = 'grid'; // 'grid' | 'detail'
let detailResources = [];
let detailIndex = 0;
// Stale-filter state. When true, the resource list is filtered to those
// returned by /api/resources/stale (no recall hits in the last N days).
let staleFilterActive = false;
let staleIdSet = null;          // Set<string> of stale resource ids, or null
const STALE_WINDOW_DAYS = 30;

// Batch selection
let selectMode = false;
let selectedIds = new Set();

async function loadTags() {
    try {
        const tags = await API.getTags();
        const $bar = $('#tags-bar');
        let html = `<span class="tag tag-filter ${!activeTag ? 'active' : ''}" data-tag="">All</span>`;
        tags.forEach(t => {
            const c = getTagColor(t);
            html += `<span class="tag tag-filter ${activeTag === t ? 'active' : ''}" data-tag="${escHtml(t)}" style="color:${c};border-color:${c};background:${c}1a;">${escHtml(t)}</span>`;
        });
        $bar.html(html);
    } catch (e) {
        console.error(e);
    }
}

async function loadResources(showSkeleton = true) {
    currentPage = 1;
    totalResources = 0;
    if (showSkeleton) renderSkeleton();
    try {
        // Refresh the stale set so both the banner and the filter switch
        // reflect the current pool state. Failure here is silent — stale
        // detection is opportunistic, not load-blocking.
        await refreshStaleData();
        if (staleFilterActive && staleIdSet) {
            // The stale endpoint already filtered by recall absence; we
            // refetch via the regular list endpoint so the resource cards
            // render with the same shape as the unfiltered view, then
            // narrow client-side to ids the stale endpoint flagged.
            const all = await API.getResources(activeTag || null, 1, 500, searchTerm || null);
            const filtered = (all.items || []).filter(r => staleIdSet.has(r.id));
            totalResources = filtered.length;
            renderResourceList(filtered, false);
        } else {
            const resp = await API.getResources(activeTag || null, 1, PAGE_SIZE, searchTerm || null);
            totalResources = resp.total;
            renderResourceList(resp.items, false);
        }
    } catch (e) {
        console.error(e);
        $('#resource-list').html('<div class="empty-state">Failed to load: ' + escHtml(e.message) + '</div>');
    }
}

let latestStalePayload = null;
async function refreshStaleData() {
    try {
        const pid = getPoolId();
        if (!pid) return;
        latestStalePayload = await API.getStaleResources(pid, STALE_WINDOW_DAYS);
        staleIdSet = new Set((latestStalePayload.stale || []).map(r => r.id));
        renderStaleBanner();
        // Reflect counts in the filter button.
        const $btn = $('#btn-stale-filter');
        const count = staleIdSet.size;
        $btn.toggleClass('btn-warning', count > 0)
            .toggleClass('active', staleFilterActive);
        if (count > 0) {
            $btn.attr('data-stale-count', count);
        } else {
            $btn.removeAttr('data-stale-count');
        }
    } catch (e) { /* silent */ }
}

function renderStaleBanner() {
    const $b = $('#stale-banner');
    if (!latestStalePayload) { $b.hide(); return; }
    const n = (latestStalePayload.stale || []).length;
    if (n === 0) { $b.hide(); return; }
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const msg = window.i18n
        ? window.i18n.tf('resources.stale_banner', { n, days: STALE_WINDOW_DAYS })
        : `${n} resources haven't been recalled in the last ${STALE_WINDOW_DAYS} days.`;
    const reviewLabel = t('resources.stale_review');
    $b.html(`
        <span class="stale-banner-icon">🕒</span>
        <span class="stale-banner-text">${escHtml(msg)}</span>
        <a class="btn btn-sm" href="/approvals.html#stale">${escHtml(reviewLabel)}</a>
        <button class="btn btn-sm" id="stale-banner-toggle">${
            escHtml(staleFilterActive ? t('resources.stale_show_all') : t('resources.stale_show_only'))
        }</button>
    `).show();
}

function renderSkeleton(count = 6) {
    const items = Array.from({ length: count }).map(() => `
        <div class="resource-card skeleton-card">
            <div class="skeleton-line skeleton-line-title"></div>
            <div class="skeleton-line skeleton-line-content"></div>
            <div class="skeleton-line skeleton-line-content short"></div>
            <div class="skeleton-chips">
                <span class="skeleton-chip"></span><span class="skeleton-chip"></span><span class="skeleton-chip"></span>
            </div>
        </div>`).join('');
    $('#resource-list').html(items);
}

function showImportErrorsPanel(created, total, errors) {
    $('.import-errors-panel').remove();
    const rows = errors.map(e => `<tr><td>${e.row}</td><td>${escHtml(e.reason)}</td></tr>`).join('');
    const tsv = errors.map(e => `${e.row}\t${e.reason}`).join('\n');
    const $panel = $(`<div class="import-errors-panel">
        <div class="import-errors-header">
            <span>Imported ${created}/${total}. <span style="color:#ef5350;">${errors.length} failed</span>.</span>
            <button class="btn btn-sm" id="import-errors-copy">Copy rows</button>
            <button class="btn btn-sm" id="import-errors-close">Close</button>
        </div>
        <table class="import-errors-table">
            <thead><tr><th>Row</th><th>Reason</th></tr></thead>
            <tbody>${rows}</tbody>
        </table>
    </div>`);
    $('body').append($panel);
    $panel.on('click', '#import-errors-close', () => $panel.remove());
    $panel.on('click', '#import-errors-copy', () => {
        copyText(tsv).then(() => showToast('Copied failing rows to clipboard', 'success'));
    });
}

function openTagColorPicker(tag, x, y) {
    $('.tag-color-picker').remove();
    const palette = ['#42a5f5', '#66bb6a', '#ab47bc', '#ffa726', '#ef5350', '#26c6da', '#ec407a', '#8d6e63', '#5c6bc0', '#78909c', '#d4e157', '#29b6f6'];
    const current = getTagColor(tag);
    const swatches = palette.map(c => `<span class="tag-color-swatch ${c === current ? 'active' : ''}" data-color="${c}" style="background:${c};"></span>`).join('');
    const $picker = $(`<div class="tag-color-picker" style="left:${x}px;top:${y}px;">
        <div class="tag-color-picker-title">Color for <b>${escHtml(tag)}</b></div>
        <div class="tag-color-swatches">${swatches}</div>
        <div class="tag-color-picker-actions">
            <button class="btn btn-sm" data-action="reset">Reset</button>
            <button class="btn btn-sm" data-action="close">Close</button>
        </div>
    </div>`);
    $('body').append($picker);
    $picker.on('click', '.tag-color-swatch', function () {
        setTagColor(tag, $(this).data('color'));
        $picker.remove();
        loadTags();
        if (viewMode === 'detail') renderDetailSidebar();
        else loadResources(false);
    });
    $picker.on('click', '[data-action="reset"]', function () {
        setTagColor(tag, null);
        $picker.remove();
        loadTags();
        if (viewMode === 'detail') renderDetailSidebar();
        else loadResources(false);
    });
    $picker.on('click', '[data-action="close"]', () => $picker.remove());
    setTimeout(() => {
        $(document).one('click.tagpicker', () => $picker.remove());
    }, 0);
}

async function loadMore() {
    if (isLoadingMore) return;
    const loaded = $('#resource-list .resource-card').length;
    if (loaded >= totalResources) return;
    isLoadingMore = true;
    currentPage++;
    try {
        const resp = await API.getResources(activeTag || null, currentPage, PAGE_SIZE, searchTerm || null);
        renderResourceList(resp.items, true);
    } catch (e) {
        console.error(e);
    } finally {
        isLoadingMore = false;
    }
}

function getMasonryColumnCount() {
    const w = window.innerWidth;
    if (w <= 600) return 2;
    if (w <= 900) return 3;
    if (w <= 1200) return 4;
    return 5;
}

function ensureMasonryColumns(n) {
    const $list = $('#resource-list');
    let $cols = $list.children('.resource-list-col');
    if ($cols.length === n) return $cols;
    // Column count changed (e.g. window resize). Collect existing cards in
    // visual order and re-distribute. Existing card DOM nodes are reused.
    const existingCards = [];
    $cols.each(function () {
        $(this).children('.resource-card').each(function () { existingCards.push(this); });
    });
    $list.empty();
    for (let i = 0; i < n; i++) $list.append('<div class="resource-list-col"></div>');
    $cols = $list.children('.resource-list-col');
    if (existingCards.length) {
        existingCards.forEach(card => appendToShortestColumn(card));
    }
    return $cols;
}

function appendToShortestColumn(cardNode) {
    const $cols = $('#resource-list').children('.resource-list-col');
    if (!$cols.length) return;
    let shortest = $cols[0];
    let shortestH = shortest.offsetHeight;
    for (let i = 1; i < $cols.length; i++) {
        const h = $cols[i].offsetHeight;
        if (h < shortestH) { shortest = $cols[i]; shortestH = h; }
    }
    shortest.appendChild(cardNode);
}

function renderResourceList(resources, append) {
    const $list = $('#resource-list');
    if (!append && !resources.length) {
        if (searchTerm || activeTag) {
            $list.html(`<div class="empty-state">
                <div class="empty-state-title">No matches</div>
                <div class="empty-state-hint">No resources match the current filter.</div>
                <button class="btn btn-sm" id="btn-clear-filters">Clear filters</button>
            </div>`);
        } else {
            $list.html(`<div class="empty-state empty-state-onboarding">
                <div class="empty-state-icon">📦</div>
                <div class="empty-state-title">Your pool is empty</div>
                <div class="empty-state-hint">Add your first resource, or import a JSON/CSV file.</div>
                <div class="empty-state-actions">
                    <button class="btn btn-primary" id="empty-add">+ Add Resource</button>
                    <button class="btn" id="empty-import">Import JSON/CSV</button>
                </div>
            </div>`);
        }
        return;
    }
    const kw = searchTerm || '';
    const html = resources.map(r => {
        // Grid view caps each chip-list to keep card heights even.
        // The full lists are still visible in Detail view.
        const descChips = r.descriptors.slice(0, 3);
        const moreDesc = r.descriptors.length > 3 ? `+${r.descriptors.length - 3}` : '';
        const tagChips = (r.tags || []).slice(0, 4);
        const moreTags = (r.tags || []).length > 4 ? `+${r.tags.length - 4}` : '';
        const contentPreview = r.content.length > 80 ? r.content.slice(0, 80) + '...' : r.content;
        const isSelected = selectedIds.has(r.id);
        const counts = r.descriptor_recall_counts || {};
        const active = r.descriptors.filter(d => counts[d] > 0).length;
        const coverage = r.descriptors.length ? Math.round((active / r.descriptors.length) * 100) : 0;
        const covColor = coverage >= 70 ? '#66bb6a' : (coverage >= 30 ? '#ffa726' : '#ef5350');
        // Render custom-field chips, e.g. "region: cn", "priority: 5".
        const customEntries = r.custom ? Object.entries(r.custom).filter(([_, v]) => v != null && v !== '') : [];
        const customCap = 3;
        const customShown = customEntries.slice(0, customCap);
        const customMore = customEntries.length > customCap ? customEntries.length - customCap : 0;
        const customHtml = customShown.length
            ? `<div class="resource-card-custom">${customShown.map(([k, v]) => {
                let display;
                if (Array.isArray(v)) display = v.join(', ');
                else if (typeof v === 'boolean') display = v ? 'true' : 'false';
                else display = String(v);
                if (display.length > 24) display = display.slice(0, 22) + '…';
                return `<span class="resource-custom-chip" title="${escHtml(k)} = ${escHtml(String(v))}"><span class="resource-custom-key">${escHtml(k)}</span>: ${escHtml(display)}</span>`;
            }).join('')}${customMore ? `<span class="resource-custom-chip resource-key-more">+${customMore}</span>` : ''}</div>`
            : '';
        return `
        <div class="resource-card ${isSelected ? 'selected' : ''} ${selectMode ? 'select-mode' : ''}" data-id="${r.id}" title="${escHtml(r.content)}">
            <div class="resource-card-head">
                <div class="resource-card-title">${highlightKw(r.name, kw)}</div>
                ${r.recall_count ? `<span class="resource-card-hits" title="${r.recall_count} recall hits">${r.recall_count}</span>` : ''}
            </div>
            <div class="resource-card-content">${highlightKw(contentPreview, kw)}</div>
            ${descChips.length ? `<div class="resource-card-keys">
                ${descChips.map(k => `<span class="resource-key-chip">${highlightKw(k, kw)}</span>`).join('')}
                ${moreDesc ? `<span class="resource-key-chip resource-key-more">${moreDesc}</span>` : ''}
            </div>` : ''}
            ${customHtml}
            <div class="resource-card-footer">
                <div class="resource-card-tags">${renderTags(tagChips)}${moreTags ? `<span class="tag tag-more">${moreTags}</span>` : ''}</div>
                <div class="resource-card-meta" title="Descriptors · Candidates · Test queries">${r.descriptors.length}d · ${r.candidates ? r.candidates.length : 0}c · ${r.test_queries.length}q</div>
            </div>
            <div class="resource-coverage-bar" title="Descriptor coverage: ${active}/${r.descriptors.length} (${coverage}%)">
                <div class="resource-coverage-fill" style="width:${coverage}%;background:${covColor};"></div>
            </div>
            <button class="resource-card-detail btn-detail" data-id="${r.id}" title="Open in Detail mode" aria-label="Open in Detail mode">⤢</button>
            <button class="resource-card-del btn-delete" data-id="${r.id}" title="Delete">&times;</button>
        </div>`;
    }).join('');

    if (!append) {
        // Fresh render: wipe and rebuild columns from scratch.
        $list.empty();
        const n = getMasonryColumnCount();
        for (let i = 0; i < n; i++) $list.append('<div class="resource-list-col"></div>');
    } else {
        // Append path: make sure column wrappers exist (they should, but if the
        // previous render produced an empty-state instead, recreate them).
        ensureMasonryColumns(getMasonryColumnCount());
    }
    // Parse the new cards and distribute into the shortest column.
    const $tmp = $('<div>').html(html);
    $tmp.children('.resource-card').each(function () {
        appendToShortestColumn(this);
    });
}

// Form state
let editingDescriptors = [];
let editingTestQueries = [];
let editingCandidates = [];
let editingDescriptorRecallCounts = {};
let poolCustomFields = [];  // schema for the active pool's custom fields

// Display-only sort for descriptors list. Cycles original → desc → asc → original.
// Never mutates editingDescriptors — sorting only affects rendering order, so
// saving the resource preserves the original descriptor sequence.
let descSortMode = 'original';

// Sort labels are i18n keys; resolved at render time so they switch live.
const DESC_SORT_LABELS = {
    original: 'resources.sort_original',
    desc:     'resources.sort_most_hits',
    asc:      'resources.sort_least_hits',
};

function projectDescriptorView() {
    const items = editingDescriptors.map((k, i) => ({ k, i, h: editingDescriptorRecallCounts[k] || 0 }));
    if (descSortMode === 'desc') items.sort((a, b) => b.h - a.h || a.i - b.i);
    else if (descSortMode === 'asc') items.sort((a, b) => a.h - b.h || a.i - b.i);
    return items;
}

function updateDescSortButtonLabel() {
    const $btn = $('#btn-desc-sort');
    if ($btn.length) $btn.text(i18n.t(DESC_SORT_LABELS[descSortMode])).toggleClass('btn-primary', descSortMode !== 'original');
}

function cycleDescSort() {
    descSortMode = descSortMode === 'original' ? 'desc'
                  : descSortMode === 'desc'   ? 'asc'
                  : 'original';
    renderKQPanel();
}

async function ensurePoolCustomFields() {
    if (poolCustomFields.length) return poolCustomFields;
    const pool = await getCurrentPool();
    poolCustomFields = (pool && pool.custom_fields) ? pool.custom_fields : [];
    return poolCustomFields;
}

function renderCustomFieldsForm(custom) {
    const $section = $('#form-custom-fields-section');
    const $list = $('#form-custom-fields-list');
    if (!poolCustomFields.length) {
        $section.hide();
        return;
    }
    custom = custom || {};
    $section.show();
    $list.html(poolCustomFields.map(f => {
        const val = custom[f.key];
        const label = f.label || f.key;
        const requiredMark = f.required ? ' <span class="form-custom-required">*</span>' : '';
        const hint = f.description ? `<span class="form-kq-hint">${escHtml(f.description)}</span>` : '';
        let input = '';
        if (f.type === 'bool') {
            input = `<select class="form-custom-input" data-key="${escHtml(f.key)}" data-type="bool">
                <option value="" ${val == null ? 'selected' : ''}>—</option>
                <option value="true" ${val === true ? 'selected' : ''}>true</option>
                <option value="false" ${val === false ? 'selected' : ''}>false</option>
            </select>`;
        } else if (f.type === 'tags') {
            const arr = Array.isArray(val) ? val : (val ? String(val).split(',') : []);
            input = `<input type="text" class="form-custom-input" data-key="${escHtml(f.key)}" data-type="tags"
                placeholder="comma-separated" value="${escHtml(arr.join(', '))}">`;
        } else if (f.type === 'number') {
            input = `<input type="number" step="any" class="form-custom-input" data-key="${escHtml(f.key)}" data-type="number"
                value="${val == null ? '' : escHtml(String(val))}">`;
        } else {
            input = `<input type="text" class="form-custom-input" data-key="${escHtml(f.key)}" data-type="string"
                value="${val == null ? '' : escHtml(String(val))}">`;
        }
        return `
            <div class="form-custom-row">
                <label class="form-custom-label">
                    <span class="form-custom-key">${escHtml(label)}${requiredMark}</span>
                    <span class="form-custom-type">${escHtml(f.type)}</span>
                </label>
                ${input}
                ${hint}
            </div>
        `;
    }).join(''));
}

function readCustomFieldsFromForm() {
    const out = {};
    $('#form-custom-fields-list .form-custom-input').each(function () {
        const key = $(this).data('key');
        const type = $(this).data('type');
        const raw = $(this).val();
        if (raw == null || raw === '') return;
        if (type === 'bool') {
            out[key] = raw === 'true';
        } else if (type === 'tags') {
            const list = raw.split(',').map(t => t.trim()).filter(Boolean);
            if (list.length) out[key] = list;
        } else if (type === 'number') {
            const n = Number(raw);
            if (!Number.isNaN(n)) out[key] = n;
        } else {
            out[key] = String(raw).trim();
        }
    });
    return out;
}

function getAllTexts() {
    return new Set([...editingDescriptors, ...editingCandidates, ...editingTestQueries].map(s => s.trim().toLowerCase()));
}

function isDuplicateIn(list, text) {
    const k = text.trim().toLowerCase();
    return list.some(s => s.trim().toLowerCase() === k);
}

function fillForm(resource) {
    // New resource = fresh sort; switching resources also resets so the
    // sort label always reflects the visible content.
    descSortMode = 'original';
    $('#form-id').val(resource ? resource.id : '');
    if (resource) {
        $('#form-resource-id').text(resource.id).show();
        // Editing an existing resource: id is fixed, hide the optional-id input.
        $('#form-id-input').val(resource.id).prop('disabled', true).closest('.form-group').hide();
    } else {
        $('#form-resource-id').hide();
        // New resource: expose the optional-id input.
        $('#form-id-input').val('').prop('disabled', false).closest('.form-group').show();
    }
    $('#form-name').val(resource ? resource.name : '');
    $('#form-content').val(resource ? resource.content : '');
    $('#form-notes').val(resource ? resource.notes : '');
    $('#form-tags').val(resource ? resource.tags.join(', ') : '');
    editingDescriptors = resource ? [...resource.descriptors] : [];
    editingTestQueries = resource ? [...resource.test_queries] : [];
    editingCandidates = resource && resource.candidates ? [...resource.candidates] : [];
    editingDescriptorRecallCounts = resource && resource.descriptor_recall_counts ? resource.descriptor_recall_counts : {};
    renderKQPanel();
    // Custom fields: render form rows for whatever the active pool's schema declares.
    ensurePoolCustomFields().then(() => {
        renderCustomFieldsForm(resource ? (resource.custom || {}) : {});
        // Snapshot AFTER custom fields render so the baseline includes them.
        formBaseline = snapshotFormState();
    });
    formBaseline = snapshotFormState();
}

// Form-dirty tracking: snapshot the form state right after it's filled, then
// compare on prev/next/exit to warn before discarding unsaved edits.
let formBaseline = null;

function snapshotFormState() {
    return JSON.stringify({
        name: $('#form-name').val(),
        content: $('#form-content').val(),
        notes: $('#form-notes').val(),
        tags: $('#form-tags').val(),
        descriptors: editingDescriptors,
        candidates: editingCandidates,
        test_queries: editingTestQueries,
        custom: readCustomFieldsFromForm(),
    });
}

function isFormDirty() {
    if (formBaseline == null) return false;
    return snapshotFormState() !== formBaseline;
}

// Confirm before navigating away from a dirty detail form. Returns true if
// the navigation should proceed (saved or user discarded), false if cancelled.
async function confirmDiscardIfDirty() {
    if (!isFormDirty()) return true;
    const choice = await showSaveDiscardCancel('You have unsaved changes. Save before switching?');
    if (choice === 'save') {
        const result = await doSave();
        if (!result) return false;
        if (!result.isNew) {
            const r = await API.getResource(result.id);
            detailResources[detailIndex] = r;
            renderDetailSidebar();
        }
        showToast('Resource saved', 'success');
        return true;
    }
    if (choice === 'discard') return true;
    return false; // cancel
}

function openModal(title, resource = null) {
    if (viewMode === 'detail') return;
    $('#modal-title').text(title);
    fillForm(resource);
    // "Open in Detail" only makes sense for an existing resource — hide it
    // when we're creating a new one (no id to navigate to yet).
    if (resource && resource.id) {
        $('#btn-open-in-detail').data('rid', resource.id).show();
    } else {
        $('#btn-open-in-detail').hide();
    }
    $('#resource-modal').addClass('active');
}

function closeModal() {
    $('#resource-modal').removeClass('active');
}

const DESC_PRUNE_THRESHOLD = 8;

function zeroRecallDescriptors() {
    return editingDescriptors
        .map((k, i) => ({ k, i, h: editingDescriptorRecallCounts[k] || 0 }))
        .filter(x => x.h === 0);
}

function renderDescPruneHint() {
    const $hint = $('#desc-prune-hint');
    if (!$hint.length) return;
    // Need a saved resource with production hit data — skip on brand-new
    // forms where every count is zero by definition.
    const anyHits = editingDescriptors.some(k => (editingDescriptorRecallCounts[k] || 0) > 0);
    const total = editingDescriptors.length;
    const zeroes = zeroRecallDescriptors();
    if (!anyHits || total <= DESC_PRUNE_THRESHOLD || zeroes.length === 0) {
        $hint.hide().empty();
        return;
    }
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const tf = window.i18n ? window.i18n.tf.bind(window.i18n) : (k, v) => k + JSON.stringify(v);
    $hint.html(`
        <div class="desc-prune-hint-body">
            <span class="desc-prune-hint-icon">💡</span>
            <span class="desc-prune-hint-text">${escHtml(tf('resources.prune_hint', { n: zeroes.length, total }))}</span>
            <button type="button" class="btn btn-sm" id="btn-desc-highlight-zero">${escHtml(t('resources.prune_highlight'))}</button>
            <button type="button" class="btn btn-sm btn-warning" id="btn-desc-remove-zero">${escHtml(t('resources.prune_remove_all'))}</button>
        </div>
    `).show();
}

function renderKQPanel() {
    const $desc = $('#form-descriptors-list');
    const $cand = $('#form-candidates-list');
    const $tq = $('#form-test-queries-list');
    // Display-only ordering for descriptors. The underlying array's index
    // order is preserved (it's what gets saved); we only project into a
    // viewing order so the sort button never mutates persisted data.
    const descView = projectDescriptorView();
    updateDescSortButtonLabel();
    // Reserve the hits column only when at least one descriptor has hits.
    // If all are zero, drop the slot entirely so rows align flush left.
    const anyHits = descView.some(({ k }) => (editingDescriptorRecallCounts[k] || 0) > 0);
    $desc.html(descView.map(({ k, i }) => {
        const hitCount = editingDescriptorRecallCounts[k] || 0;
        const hitsSlot = anyHits
            ? `<div class="form-kq-hits-slot">${hitCount ? `<span class="desc-hit-count" title="Recalled ${hitCount} times">${hitCount}</span>` : ''}</div>`
            : '';
        return `
        <div class="form-kq-desc-row">
            ${hitsSlot}
            <div class="form-kq-row">
                <div class="form-kq-side form-kq-side-left"></div>
                <div class="form-kq-item">
                    <textarea class="form-kq-input desc-input" data-idx="${i}" rows="1">${escHtml(k)}</textarea>
                    <div class="form-kq-actions form-kq-actions-right">
                        <button type="button" class="kq-icon-btn kq-icon-del btn-desc-del" data-idx="${i}" ${editingDescriptors.length <= 1 ? 'disabled' : ''} title="Delete">×</button>
                    </div>
                </div>
                <div class="form-kq-side form-kq-side-right">
                    <button type="button" class="kq-icon-btn kq-icon-move kq-side-btn btn-desc-to-cand" data-idx="${i}" title="Move to Candidates">→</button>
                </div>
            </div>
        </div>`;
    }).join('') || '<div style="color:var(--text-secondary);font-size:11px;padding:4px;">At least 1 descriptor required</div>');

    // Low-yield descriptor hint: when the resource has > 8 descriptors and
    // some have never matched a query, suggest pruning. Hits are an ambient
    // production signal — hidden until threshold so newly-created resources
    // (with all-zero counts) don't get nagged.
    renderDescPruneHint();

    $cand.html(editingCandidates.map((c, i) => `
        <div class="form-kq-row">
            <div class="form-kq-side form-kq-side-left">
                <button type="button" class="kq-icon-btn kq-icon-move kq-side-btn btn-cand-to-desc" data-idx="${i}" title="Move to Descriptors">←</button>
            </div>
            <div class="form-kq-item">
                <textarea class="form-kq-input cand-input" data-idx="${i}" rows="1">${escHtml(c)}</textarea>
                <div class="form-kq-actions form-kq-actions-right">
                    <button type="button" class="kq-icon-btn kq-icon-del btn-cand-del" data-idx="${i}" title="Delete">×</button>
                </div>
            </div>
            <div class="form-kq-side form-kq-side-right">
                <button type="button" class="kq-icon-btn kq-icon-move kq-side-btn btn-cand-to-tq" data-idx="${i}" title="Move to Test Queries">→</button>
            </div>
        </div>
    `).join('') || `<div style="color:var(--text-secondary);font-size:11px;padding:4px;">${escHtml(i18n.t('resources.click_generate'))}</div>`);

    $tq.html(editingTestQueries.map((q, i) => `
        <div class="form-kq-row">
            <div class="form-kq-side form-kq-side-left">
                <button type="button" class="kq-icon-btn kq-icon-move kq-side-btn btn-tq-to-cand" data-idx="${i}" title="Move to Candidates">←</button>
            </div>
            <div class="form-kq-item">
                <textarea class="form-kq-input tq-input" data-idx="${i}" rows="1">${escHtml(q)}</textarea>
                <div class="form-kq-actions form-kq-actions-right">
                    <button type="button" class="kq-icon-btn kq-icon-del btn-tq-del" data-idx="${i}" title="Delete">×</button>
                </div>
            </div>
            <div class="form-kq-side form-kq-side-right"></div>
        </div>
    `).join('') || '<div style="color:var(--text-secondary);font-size:11px;padding:4px;">No test queries</div>');

    // Inject A/B Test button in detail mode (after Candidates header)
    if (viewMode === 'detail' && !$('#btn-ab-test').length) {
        $('.form-kq-col-center .form-kq-header').append(' <button type="button" class="btn btn-sm" id="btn-ab-test" title="A/B test candidates vs descriptors" data-i18n="resources.ab_test">' + escHtml(i18n.t('resources.ab_test')) + '</button>');
    }
}

async function doSave() {
    const id = $('#form-id').val();
    const customIdRaw = ($('#form-id-input').val() || '').trim();
    const name = $('#form-name').val().trim();
    const content = $('#form-content').val().trim();
    const notes = $('#form-notes').val().trim();
    const tags = $('#form-tags').val().split(',').map(t => t.trim()).filter(Boolean);
    const custom = readCustomFieldsFromForm();

    if (!name || !editingDescriptors.length || !content) {
        showToast('Name, at least 1 descriptor, and content are required.', 'warning');
        return false;
    }

    try {
        if (id) {
            await API.updateResource(id, { name, descriptors: editingDescriptors, test_queries: editingTestQueries, candidates: editingCandidates, content, notes, tags, custom });
            return { id, isNew: false };
        } else {
            const payload = { name, descriptors: editingDescriptors, test_queries: editingTestQueries, candidates: editingCandidates, content, notes, tags, custom };
            if (customIdRaw) payload.id = customIdRaw;
            const created = await API.createResource(payload);
            return { id: created.id, isNew: true };
        }
    } catch (e) {
        console.error('Save failed', e, { id, name, descriptors: editingDescriptors, candidates: editingCandidates, test_queries: editingTestQueries });
        showToast(e.message, 'error');
        return null;
    }
}

async function saveResource(e) {
    e.preventDefault();
    // Find the active submit button inside the resource form. Disable it
    // for the duration of the save to block double-submits.
    const $btn = $('#resource-form button[type="submit"]').first();
    const orig = $btn.length ? $btn.text() : '';
    if ($btn.length) $btn.prop('disabled', true).text(window.i18n ? window.i18n.t('generic.saving') || orig : orig);
    try {
        const result = await doSave();
        if (result) {
            closeModal();
            loadTags();
            loadResources();
            showToast(result.isNew ? 'Resource created' : 'Resource saved', 'success');
        }
    } finally {
        if ($btn.length) $btn.prop('disabled', false).text(orig);
    }
}

// === Detail Mode ===

async function enterDetailMode(opts = {}) {
    viewMode = 'detail';
    if (selectMode) exitSelectMode();
    $('#btn-select-mode').prop('disabled', true).attr('title', 'Select mode is only available in Grid view');
    $('#resource-list, #tags-bar').hide();
    $('#detail-view').css('display', 'flex');

    // Move the form into the detail panel. The form's internal 2-col grid
    // (#resource-form-grid) is the same in modal and detail mode — only the
    // outer container changes. Health panel slots in at the top of the meta
    // column for detail mode.
    $('#resource-form .form-actions').hide();
    $('#resource-form').appendTo('#detail-panel');
    if (!$('#detail-health-panel').length) {
        $('#resource-meta-col').prepend('<div id="detail-health-panel"></div>');
    }

    await loadDetailList();
    if (!detailResources.length) return;
    // If a specific resource was requested (e.g. from the ⤢ button on a
    // grid card or from the URL), land on it directly. Otherwise fall back
    // to the first one so the panel isn't empty.
    let targetIdx = 0;
    if (opts.initialId != null) {
        const wanted = String(opts.initialId);
        const idx = detailResources.findIndex(r => String(r.id) === wanted);
        if (idx >= 0) targetIdx = idx;
    }
    selectDetail(targetIdx);
}

function exitDetailMode() {
    viewMode = 'grid';
    $('#detail-view').css('display', 'none');
    $('#resource-list, #tags-bar').show();
    $('#btn-select-mode').prop('disabled', false).attr('title', '');

    // Health panel only belongs in detail mode.
    $('#detail-health-panel').remove();
    $('#resource-form .form-actions').show();
    $('#resource-form').appendTo('#resource-modal .modal-content');
    loadResources();
}

async function loadDetailList() {
    try {
        const resp = await API.getResources(activeTag || null, 1, 500, searchTerm || null);
        detailResources = resp.items;
        renderDetailSidebar();
    } catch (e) {
        console.error(e);
    }
}

function renderDetailSidebar() {
    const $list = $('#detail-sidebar-list');
    if (!detailResources.length) {
        $list.html('<div style="padding:12px;color:var(--text-secondary);font-size:12px;">No resources</div>');
        return;
    }
    $list.html(detailResources.map((r, i) => `
        <div class="detail-sidebar-item ${i === detailIndex ? 'active' : ''}" data-idx="${i}">
            <div class="detail-sidebar-name">${escHtml(r.name)}</div>
            <div class="detail-sidebar-stats">${r.descriptors.length}d ${r.candidates ? r.candidates.length : 0}c ${r.test_queries.length}q ${r.recall_count || 0}hits</div>
        </div>
    `).join(''));
}

async function selectDetail(index) {
    if (index < 0 || index >= detailResources.length) return;
    detailIndex = index;
    renderDetailSidebar();
    const r = await API.getResource(detailResources[index].id);
    fillForm(r);
    loadResourceHealth(r.id);
    updateDetailNav();
    setUrlState({ view: 'detail', id: r.id }, true);
    // Scroll sidebar active item into view
    const $active = $('#detail-sidebar-list .active');
    if ($active.length) $active[0].scrollIntoView({ block: 'nearest' });
}

function updateDetailNav() {
    const total = detailResources.length;
    $('#detail-nav-info').text(`${detailIndex + 1} / ${total}`);
    $('#btn-prev').prop('disabled', detailIndex <= 0);
    $('#btn-next').prop('disabled', detailIndex >= total - 1);
}

// === Batch Selection ===

function enterSelectMode() {
    selectMode = true;
    $('#btn-select-mode').addClass('active');
    $('.resource-card').addClass('select-mode');
}

function exitSelectMode() {
    selectMode = false;
    selectedIds.clear();
    $('#btn-select-mode').removeClass('active');
    $('.resource-card').removeClass('select-mode selected');
    updateBatchBar();
}

function updateBatchBar() {
    const count = selectedIds.size;
    if (count > 0) {
        $('#batch-bar').show();
        $('#batch-count').text(i18n.tf('resources.selected_count', {n: count}));
    } else {
        $('#batch-bar').hide();
    }
}

function toggleSelection(id) {
    if (selectedIds.has(id)) {
        selectedIds.delete(id);
    } else {
        selectedIds.add(id);
    }
    $(`.resource-card[data-id="${id}"]`).toggleClass('selected', selectedIds.has(id));
    updateBatchBar();
}

function clearSelection() {
    selectedIds.clear();
    $('.resource-card').removeClass('selected');
    updateBatchBar();
}

function renderABTestResults(resp) {
    const a = resp.group_a, b = resp.group_b;
    const cmp = (av, bv) => av > bv ? '<span style="color:#66bb6a;">↑</span>' : (av < bv ? '<span style="color:#ef5350;">↓</span>' : '=');
    const winner = (av, bv, label) => av > bv ? `${label} A` : (bv > av ? `${label} B` : 'Tie');
    const recallWinner = winner(a.recall_at_n, b.recall_at_n, 'Group');
    // Count flips
    let flipAtoB = 0; // A hit, B miss
    let flipBtoA = 0; // A miss, B hit
    const detailsRows = a.details.map((da, i) => {
        const db = b.details[i] || {};
        let cls = '';
        if (da.hit && !db.hit) { cls = 'ab-row-a'; flipAtoB++; }
        else if (!da.hit && db.hit) { cls = 'ab-row-b'; flipBtoA++; }
        return `<tr class="${cls}">
            <td>${escHtml(da.query)}</td>
            <td>${da.hit ? `✓ #${da.rank}` : '✗'}</td>
            <td>${db.hit ? `✓ #${db.rank}` : '✗'}</td>
        </tr>`;
    }).join('');
    const summary = `B gains ${flipBtoA} queries · loses ${flipAtoB}`;
    const bWins = b.recall_at_n > a.recall_at_n;
    $('#ab-test-results').html(`
        <div class="ab-metrics">
            <div class="ab-metric-card ${!bWins ? 'ab-metric-winner' : ''}">
                <div class="ab-metric-label">Group A (Current Descriptors)</div>
                <div class="ab-metric-vals">
                    <div>Recall@${resp.top_n}: <b>${(a.recall_at_n * 100).toFixed(1)}%</b></div>
                    <div>MRR@${resp.top_n}: <b>${a.mrr_at_n.toFixed(3)}</b></div>
                    <div class="ab-metric-count">${a.descriptors.length} descriptors</div>
                </div>
            </div>
            <div class="ab-metric-card ${bWins ? 'ab-metric-winner' : ''}">
                <div class="ab-metric-label">Group B (Candidates)</div>
                <div class="ab-metric-vals">
                    <div>Recall@${resp.top_n}: <b>${(b.recall_at_n * 100).toFixed(1)}%</b> ${cmp(b.recall_at_n, a.recall_at_n)}</div>
                    <div>MRR@${resp.top_n}: <b>${b.mrr_at_n.toFixed(3)}</b> ${cmp(b.mrr_at_n, a.mrr_at_n)}</div>
                    <div class="ab-metric-count">${b.descriptors.length} descriptors</div>
                </div>
            </div>
        </div>
        <div class="ab-winner">
            Winner by Recall: <b>${recallWinner}</b>
            <span class="ab-summary">${summary}</span>
            ${bWins ? '<button class="btn btn-sm btn-primary" id="btn-ab-apply">Apply Group B as Descriptors</button>' : ''}
        </div>
        <table class="ab-details-table">
            <thead><tr><th>Test Query</th><th>Group A</th><th>Group B</th></tr></thead>
            <tbody>${detailsRows}</tbody>
        </table>
    `);
}

async function loadResourceHealth(resourceId) {
    if (!resourceId) {
        $('#detail-health-panel').html('');
        return;
    }
    try {
        const h = await API.getResourceHealth(resourceId);
        const cov = Math.round(h.coverage_rate * 100);
        const covColor = cov >= 70 ? '#66bb6a' : (cov >= 30 ? '#ffa726' : '#ef5350');
        $('#detail-health-panel').html(`
            <div class="health-header" id="health-toggle">${escHtml(i18n.t('resources.btn_health'))} <span class="health-arrow" aria-hidden="true"></span></div>
            <div class="health-body" id="health-body">
                <div class="health-stats">
                    <div class="health-stat"><div class="health-stat-val">${h.recall_count}</div><div class="health-stat-label">${escHtml(i18n.t('resources.health_total_hits'))}</div></div>
                    <div class="health-stat"><div class="health-stat-val">${h.active_descriptors}/${h.total_descriptors}</div><div class="health-stat-label">${escHtml(i18n.t('resources.health_active_desc'))}</div></div>
                    <div class="health-stat"><div class="health-stat-val">${h.avg_recall_per_descriptor.toFixed(2)}</div><div class="health-stat-label">${escHtml(i18n.t('resources.health_avg_per_desc'))}</div></div>
                </div>
                <div class="health-coverage" title="${escHtml(i18n.t('resources.health_coverage'))} ${cov}%">
                    <div class="health-coverage-bar"><div class="health-coverage-fill" style="width:${cov}%;background:${covColor};"></div></div>
                    <div class="health-coverage-label">${escHtml(i18n.t('resources.health_coverage'))} ${cov}%</div>
                </div>
            </div>
        `);
    } catch (e) {
        $('#detail-health-panel').html('');
    }
}

// Event Binding
$(function () {
    // Initialize state from URL
    const urlState = getUrlState();
    if (urlState.q) { searchTerm = urlState.q; $('#resource-search').val(searchTerm); }
    if (urlState.tag) { activeTag = urlState.tag; }
    const initialView = urlState.view === 'detail' ? 'detail' : 'grid';
    const initialDetailId = urlState.id || null;

    waitForPool().then(async () => {
        if (!getPoolId()) return;
        loadTags();
        if (initialView === 'detail') {
            $('.view-toggle-btn').removeClass('active');
            $('.view-toggle-btn[data-mode="detail"]').addClass('active');
            // Pass initialId so we land on the right resource on first
            // render — no double selectDetail, no flash of resource #0.
            await enterDetailMode({ initialId: initialDetailId });
        } else {
            loadResources();
        }
    });

    // Pool change without reload — refresh data in place
    onPoolChange(() => {
        selectedIds.clear();
        updateBatchBar();
        poolCustomFields = [];  // re-fetched on next form open
        if (viewMode === 'detail') {
            loadDetailList();
        } else {
            loadTags();
            loadResources();
        }
    });

    // Re-render dynamic UI on language change.
    document.addEventListener('oxysourcing:lang-change', function () {
        // Re-render whichever view is active so JS-template strings switch.
        if (viewMode === 'detail') {
            renderKQPanel();
            // Health panel: refresh from cached resource id if shown.
            const rid = $('#form-id').val();
            if (rid) loadResourceHealth(rid);
        } else {
            loadResources();
            loadTags();
        }
        // AI draft modal button: keep label in sync if modal is open.
        if ($('#ai-draft-modal').hasClass('active')) {
            const $btn = $('#ai-draft-go');
            if (!$btn.prop('disabled')) $btn.text(i18n.t('resources.draft_btn'));
        }
    });

    // Browser back/forward navigation
    $(window).on('popstate', function () {
        const s = getUrlState();
        searchTerm = s.q || '';
        activeTag = s.tag || null;
        $('#resource-search').val(searchTerm);
        if (s.view === 'detail' && viewMode !== 'detail') {
            $('.view-toggle-btn').removeClass('active');
            $('.view-toggle-btn[data-mode="detail"]').addClass('active');
            enterDetailMode({ initialId: s.id || null });
        } else if (s.view !== 'detail' && viewMode === 'detail') {
            $('.view-toggle-btn').removeClass('active');
            $('.view-toggle-btn[data-mode="grid"]').addClass('active');
            exitDetailMode();
        } else if (viewMode === 'grid') {
            loadResources();
        }
    });

    // Resize: redistribute existing cards if the breakpoint changed.
    let resizeMasonryTimer = null;
    let lastColCount = getMasonryColumnCount();
    $(window).on('resize', function () {
        clearTimeout(resizeMasonryTimer);
        resizeMasonryTimer = setTimeout(function () {
            if (viewMode !== 'grid') return;
            const n = getMasonryColumnCount();
            if (n === lastColCount) return;
            lastColCount = n;
            ensureMasonryColumns(n);
        }, 150);
    });

    // Empty-state buttons
    $('#resource-list').on('click', '#empty-add', () => $('#btn-add-resource').click());
    $('#resource-list').on('click', '#empty-import', () => $('#btn-upload-json').click());
    $('#resource-list').on('click', '#btn-clear-filters', () => {
        searchTerm = '';
        activeTag = null;
        $('#resource-search').val('');
        $('.tag-filter').removeClass('active');
        $('.tag-filter[data-tag=""]').addClass('active');
        setUrlState({ q: null, tag: null }, true);
        loadResources();
    });

    // Tag right-click → color picker
    $(document).on('contextmenu', '.tag', function (e) {
        const text = $(this).text().trim();
        if (!text || text === 'All') return;
        e.preventDefault();
        openTagColorPicker(text, e.pageX, e.pageY);
    });

    // Keyboard shortcuts (registered once)
    registerShortcut('/', () => {
        $('#resource-search').focus().select();
        return true;
    }, 'Focus search');
    registerShortcut('n', () => {
        $('#btn-add-resource').click();
        return true;
    }, 'New resource');
    registerShortcut('Escape', () => {
        if ($('#resource-modal').hasClass('active')) {
            closeModal();
            return true;
        }
        if ($('#ab-test-modal').hasClass('active')) {
            $('#ab-test-modal').removeClass('active');
            return true;
        }
        if ($('#batch-tags-popover').is(':visible')) {
            $('#batch-tags-popover').hide();
            return true;
        }
        if (selectMode) { exitSelectMode(); return true; }
        if (viewMode === 'detail') {
            $('.view-toggle-btn[data-mode="grid"]').click();
            return true;
        }
        return false;
    }, 'Close / exit mode');
    registerShortcut('j', () => {
        if (viewMode === 'detail') {
            confirmDiscardIfDirty().then(ok => { if (ok) selectDetail(detailIndex + 1); });
            return true;
        }
        return false;
    }, 'Next (detail)');
    registerShortcut('k', () => {
        if (viewMode === 'detail') {
            confirmDiscardIfDirty().then(ok => { if (ok) selectDetail(detailIndex - 1); });
            return true;
        }
        return false;
    }, 'Prev (detail)');

    // View toggle
    $('#view-toggle').on('click', '.view-toggle-btn', function () {
        const mode = $(this).data('mode');
        if (mode === viewMode) return;
        $('.view-toggle-btn').removeClass('active');
        $(this).addClass('active');
        if (mode === 'detail') {
            enterDetailMode();
            setUrlState({ view: 'detail' });
        } else {
            exitDetailMode();
            setUrlState({ view: null, id: null });
        }
    });

    // Detail mode nav — guard each navigation against unsaved edits.
    $('#btn-prev').on('click', async () => {
        if (!await confirmDiscardIfDirty()) return;
        selectDetail(detailIndex - 1);
    });
    $('#btn-next').on('click', async () => {
        if (!await confirmDiscardIfDirty()) return;
        selectDetail(detailIndex + 1);
    });
    $('#detail-sidebar-list').on('click', '.detail-sidebar-item', async function () {
        const targetIdx = $(this).data('idx');
        if (targetIdx === detailIndex) return;
        if (!await confirmDiscardIfDirty()) return;
        selectDetail(targetIdx);
    });
    $('#btn-detail-save').on('click', async function () {
        const $btn = $(this);
        if ($btn.prop('disabled')) return;
        const orig = $btn.text();
        $btn.prop('disabled', true).text(window.i18n ? window.i18n.t('generic.saving') || orig : orig);
        let result;
        try {
            result = await doSave();
        } finally {
            $btn.prop('disabled', false).text(orig);
        }
        if (!result) return;
        if (result.isNew) {
            await loadDetailList();
            const wanted = String(result.id);
            const idx = detailResources.findIndex(r => String(r.id) === wanted);
            if (idx >= 0) {
                selectDetail(idx);
            }
            showToast('Resource created', 'success');
        } else {
            const r = await API.getResource(result.id);
            detailResources[detailIndex] = r;
            renderDetailSidebar();
            showToast('Resource saved', 'success');
        }
        // Reset dirty baseline now that the form matches what's persisted.
        formBaseline = snapshotFormState();
    });

    // Grid mode
    $('#tags-bar').on('click', '.tag-filter', function () {
        activeTag = $(this).data('tag') || null;
        currentPage = 1;
        $('.tag-filter').removeClass('active');
        $(this).addClass('active');
        setUrlState({ tag: activeTag || null });
        loadResources();
    });

    // Infinite scroll
    $('.page').on('scroll', function () {
        if (viewMode !== 'grid') return;
        const el = this;
        if (el.scrollTop + el.clientHeight >= el.scrollHeight - 200) {
            loadMore();
        }
    });

    $('#btn-add-resource').on('click', () => {
        if (viewMode === 'detail') {
            detailIndex = -1;
            $('.detail-sidebar-item').removeClass('active');
            $('#detail-health-panel').html('');
            fillForm(null);
            $('#detail-nav-info').text('New resource');
            $('#btn-prev').prop('disabled', true);
            $('#btn-next').prop('disabled', true);
            $('#form-name').focus();
            setUrlState({ view: 'detail', id: null }, true);
        } else {
            openModal(i18n.t('resources.add_resource'));
        }
    });

    // ✨ AI Draft — one-sentence idea → fully populated resource form for review.
    $('#btn-ai-draft').on('click', function () {
        $('#ai-draft-idea').val('');
        $('#ai-draft-status').hide().empty();
        $('#ai-draft-go').prop('disabled', false).text(i18n.t('resources.draft_btn'));
        $('#ai-draft-modal').addClass('active');
        setTimeout(() => $('#ai-draft-idea').focus(), 50);
    });
    // Cross-page handoff from Mine: /resources.html?ai_draft_idea=... opens
    // the modal pre-filled so the user can confirm/adjust then run the LLM.
    (function autoOpenDraftFromUrl() {
        const params = new URLSearchParams(window.location.search);
        const idea = params.get('ai_draft_idea');
        if (!idea) return;
        // Strip the param so refreshing the page doesn't re-open the modal.
        params.delete('ai_draft_idea');
        const newQs = params.toString();
        const newUrl = window.location.pathname + (newQs ? '?' + newQs : '');
        history.replaceState(null, '', newUrl);
        $('#ai-draft-idea').val(idea);
        $('#ai-draft-status').hide().empty();
        $('#ai-draft-go').prop('disabled', false).text(i18n.t('resources.draft_btn'));
        $('#ai-draft-modal').addClass('active');
        setTimeout(() => $('#ai-draft-idea').focus(), 50);
    })();
    $('#ai-draft-close, #ai-draft-cancel').on('click', () => $('#ai-draft-modal').removeClass('active'));
    async function runAiDraft() {
        const idea = ($('#ai-draft-idea').val() || '').trim();
        if (!idea) {
            $('#ai-draft-status').show().text(i18n.t('resources.draft_tell_me')).addClass('ai-status-warn');
            return;
        }
        const $btn = $('#ai-draft-go');
        $btn.prop('disabled', true).text(i18n.t('resources.drafting'));
        $('#ai-draft-status').show().removeClass('ai-status-warn ai-status-err').addClass('ai-status-info').text(i18n.t('resources.draft_asking'));
        try {
            const draft = await API.aiDraftResource(idea);
            $('#ai-draft-modal').removeClass('active');
            // Reuse the regular form. fillForm() expects a Resource shape — but
            // it reads resource.id to decide hide-id-input; for a NEW draft we
            // want the id input visible. fillForm(null) does that, then we
            // overwrite each field manually so descriptors / candidates / etc.
            // populate. (fillForm copies arrays — same shape works.)
            const synthetic = {
                id: '',
                name: draft.name || '',
                content: draft.content || '',
                notes: draft.notes || '',
                tags: draft.tags || [],
                descriptors: (draft.descriptors && draft.descriptors.length) ? draft.descriptors : [''],
                candidates: draft.candidates || [],
                test_queries: draft.test_queries || [],
                custom: draft.custom || {},
                descriptor_recall_counts: {},
            };
            // Force the "creating new" branch by clearing id before fillForm.
            fillForm(null);
            // Now override the fields with the LLM draft.
            $('#form-name').val(synthetic.name);
            $('#form-content').val(synthetic.content);
            $('#form-notes').val(synthetic.notes);
            $('#form-tags').val((synthetic.tags || []).join(', '));
            editingDescriptors = synthetic.descriptors.filter(Boolean);
            if (!editingDescriptors.length) editingDescriptors = [''];
            editingCandidates = synthetic.candidates;
            editingTestQueries = synthetic.test_queries;
            editingDescriptorRecallCounts = {};
            renderKQPanel();
            // Custom fields render after pool schema loads — re-apply draft values.
            ensurePoolCustomFields().then(() => {
                renderCustomFieldsForm(synthetic.custom);
                formBaseline = snapshotFormState();
            });
            // Pop the regular create modal so the user can review / edit.
            if (viewMode === 'detail') {
                detailIndex = -1;
                $('.detail-sidebar-item').removeClass('active');
                $('#detail-health-panel').html('');
                $('#detail-nav-info').text(i18n.t('resources.draft_nav_review'));
                $('#btn-prev').prop('disabled', true);
                $('#btn-next').prop('disabled', true);
                $('#form-name').focus();
                setUrlState({ view: 'detail', id: null }, true);
            } else {
                $('#modal-title').text(i18n.t('resources.review_ai_draft'));
                $('#btn-open-in-detail').hide();
                $('#resource-modal').addClass('active');
            }
            showToast(i18n.t('resources.draft_generated'), 'success');
        } catch (e) {
            $('#ai-draft-status').show().removeClass('ai-status-info').addClass('ai-status-err').text(e.message || String(e));
            $btn.prop('disabled', false).text(i18n.t('resources.draft_btn'));
        }
    }
    $('#ai-draft-go').on('click', runAiDraft);
    $('#ai-draft-idea').on('keydown', function (e) {
        // Cmd/Ctrl+Enter submits; plain Enter inserts newline.
        if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
            e.preventDefault();
            runAiDraft();
        }
    });
    $('#btn-upload-json').on('click', () => $('#file-upload').click());

    // Export dropdown
    $('#btn-export-json').on('click', function (e) {
        e.stopPropagation();
        $('#export-menu').toggle();
    });
    $(document).on('click', function () { $('#export-menu').hide(); });
    $('#export-menu').on('click', '.export-menu-item', async function (e) {
        e.stopPropagation();
        const format = $(this).data('format');
        $('#export-menu').hide();
        try {
            if (format === 'csv') {
                const url = appendPool('/api/resources/export?format=csv');
                const resp = await fetch(url);
                if (!resp.ok) {
                    // Server emitted an error JSON — surface it instead of
                    // saving the JSON as a fake .csv file.
                    const err = await resp.json().catch(() => ({}));
                    throw new Error(err.detail || `${resp.status} export failed`);
                }
                const blob = await resp.blob();
                const dlUrl = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = dlUrl;
                a.download = `resources_${new Date().toISOString().slice(0, 10)}.csv`;
                a.click();
                URL.revokeObjectURL(dlUrl);
            } else {
                const data = await API.exportResources('json');
                const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
                const url = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = `resources_${new Date().toISOString().slice(0, 10)}.json`;
                a.click();
                URL.revokeObjectURL(url);
            }
        } catch (e) {
            showToast('Export failed: ' + (e.message || e), 'error');
        }
    });

    // Search (debounce)
    $('#resource-search').on('input', function () {
        const v = $(this).val();
        clearTimeout(_searchDebounce);
        _searchDebounce = setTimeout(() => {
            searchTerm = v.trim();
            setUrlState({ q: searchTerm || null }, true);
            if (viewMode === 'detail') loadDetailList();
            else loadResources();
        }, 300);
    });
    // Escape clears the search input + restores the unfiltered list.
    // No-op if already empty so it doesn't fight the
    // global modal-Esc handler.
    $('#resource-search').on('keydown', function (e) {
        if (e.key !== 'Escape') return;
        if (!$(this).val()) return;
        e.stopPropagation();
        $(this).val('');
        clearTimeout(_searchDebounce);
        searchTerm = '';
        setUrlState({ q: null }, true);
        if (viewMode === 'detail') loadDetailList();
        else loadResources();
    });
    $('#file-upload').on('change', async function () {
        const file = this.files[0];
        if (!file) return;
        const isCsv = file.name.toLowerCase().endsWith('.csv');
        try {
            const text = await file.text();
            let total = 0;
            let postBody = null;
            let postUrl = null;
            let contentType = '';
            if (isCsv) {
                // Estimate row count
                total = Math.max(0, text.split(/\r?\n/).filter(l => l.trim()).length - 1);
                postBody = text;
                postUrl = appendPool('/api/resources/import_csv');
                contentType = 'text/csv';
                if (!await showConfirm(`Import ~${total} resources from CSV?`)) return;
            } else {
                const data = JSON.parse(text);
                if (!Array.isArray(data)) {
                    showToast('JSON must be an array of resources', 'error');
                    return;
                }
                total = data.length;
                postBody = JSON.stringify(data);
                postUrl = appendPool('/api/resources/batch_stream');
                contentType = 'application/json';
                if (!await showConfirm(`Import ${data.length} resources to current pool?`)) return;
            }

            const $progress = $('#import-progress');
            const $fill = $('#import-progress-fill');
            const $text = $('#import-progress-text');
            $fill.css('width', '0%');
            $text.text(`Importing... 0/${total}`);
            $progress.show();

            const resp = await fetch(postUrl, {
                method: 'POST',
                headers: { 'Content-Type': contentType },
                body: postBody,
            });
            if (!resp.ok) {
                // Surface 4xx/5xx now rather than calling getReader() on an
                // error body — the SSE loop would otherwise hang silently.
                const err = await resp.json().catch(() => ({}));
                throw new Error(err.detail || `${resp.status} import failed`);
            }

            const reader = resp.body.getReader();
            const decoder = new TextDecoder();
            let buffer = '';
            let finalResult = null;

            while (true) {
                const { done, value } = await reader.read();
                if (done) break;
                buffer += decoder.decode(value, { stream: true });
                const lines = buffer.split('\n');
                buffer = lines.pop();
                for (const line of lines) {
                    if (!line.startsWith('data: ')) continue;
                    const msg = JSON.parse(line.slice(6));
                    if (msg.done) {
                        finalResult = msg;
                    } else {
                        const pct = Math.round((msg.current / msg.total) * 100);
                        $fill.css('width', pct + '%');
                        const failedTxt = msg.failed ? ` (${msg.failed} failed)` : '';
                        $text.text(`Importing... ${msg.current}/${msg.total}${failedTxt}`);
                    }
                }
            }

            $progress.hide();
            const created = finalResult ? finalResult.created : total;
            const errors = (finalResult && finalResult.errors) || [];
            if (errors.length) {
                showImportErrorsPanel(created, total, errors);
            } else {
                showToast(`Successfully imported ${created} resources.`, 'success');
            }
            loadTags();
            if (viewMode === 'detail') loadDetailList();
            else loadResources();
        } catch (e) {
            $('#import-progress').hide();
            showToast(e.message, 'error');
        }
        this.value = '';
    });
    $('#modal-close, #btn-cancel').on('click', closeModal);

    // "Open in Detail" button in the modal footer — guard the same dirty
    // check the Prev/Next buttons use, then close the modal and switch
    // into Detail mode landing on the current resource.
    $('#btn-open-in-detail').on('click', async function () {
        const rid = $(this).data('rid');
        if (!rid) return;
        if (!await confirmDiscardIfDirty()) return;
        closeModal();
        $('.view-toggle-btn').removeClass('active');
        $('.view-toggle-btn[data-mode="detail"]').addClass('active');
        await enterDetailMode({ initialId: rid });
        setUrlState({ view: 'detail', id: rid });
    });
    $('#resource-form').on('submit', saveResource);

    // Descriptor ↔ Candidates ↔ Test Query panel interactions (delegated to document for form migration)
    $(document).on('input', '.desc-input', function () {
        editingDescriptors[$(this).data('idx')] = $(this).val();
    });
    $(document).on('input', '.cand-input', function () {
        editingCandidates[$(this).data('idx')] = $(this).val();
    });
    $(document).on('input', '.tq-input', function () {
        editingTestQueries[$(this).data('idx')] = $(this).val();
    });
    $(document).on('click', '.btn-desc-to-cand', function () {
        const idx = $(this).data('idx');
        if (editingDescriptors.length <= 1) return;
        const text = editingDescriptors[idx];
        if (isDuplicateIn(editingCandidates, text)) {
            showToast('Already in Candidates — removing from Descriptors.', 'info');
            editingDescriptors.splice(idx, 1);
        } else {
            editingCandidates.push(editingDescriptors.splice(idx, 1)[0]);
        }
        renderKQPanel();
    });
    $(document).on('click', '.btn-desc-del', function () {
        const idx = $(this).data('idx');
        if (editingDescriptors.length <= 1) return;
        editingDescriptors.splice(idx, 1);
        renderKQPanel();
    });
    $(document).on('click', '.btn-cand-to-desc', function () {
        const idx = $(this).data('idx');
        const text = editingCandidates[idx];
        if (isDuplicateIn(editingDescriptors, text)) {
            showToast('Already in Descriptors — removing from Candidates.', 'info');
            editingCandidates.splice(idx, 1);
        } else {
            editingDescriptors.push(editingCandidates.splice(idx, 1)[0]);
        }
        renderKQPanel();
    });
    $(document).on('click', '.btn-cand-to-tq', function () {
        const idx = $(this).data('idx');
        const text = editingCandidates[idx];
        if (isDuplicateIn(editingTestQueries, text)) {
            showToast('Already in Test Queries — removing from Candidates.', 'info');
            editingCandidates.splice(idx, 1);
        } else {
            editingTestQueries.push(editingCandidates.splice(idx, 1)[0]);
        }
        renderKQPanel();
    });
    $(document).on('click', '.btn-cand-del', function () {
        const idx = $(this).data('idx');
        editingCandidates.splice(idx, 1);
        renderKQPanel();
    });
    $(document).on('click', '.btn-tq-to-cand', function () {
        const idx = $(this).data('idx');
        const text = editingTestQueries[idx];
        if (isDuplicateIn(editingCandidates, text)) {
            showToast('Already in Candidates — removing from Test Queries.', 'info');
            editingTestQueries.splice(idx, 1);
        } else {
            editingCandidates.push(editingTestQueries.splice(idx, 1)[0]);
        }
        renderKQPanel();
    });
    $(document).on('click', '.btn-tq-del', function () {
        const idx = $(this).data('idx');
        editingTestQueries.splice(idx, 1);
        renderKQPanel();
    });
    // Generate button
    $(document).on('click', '#btn-generate', async function () {
        const content = $('#form-content').val().trim();
        const notes = $('#form-notes').val().trim();
        if (!content) { showToast('Content is required to generate candidates.', 'warning'); return; }
        const $btn = $(this);
        const $loading = $('#gen-loading');
        $btn.prop('disabled', true);
        $loading.show();
        try {
            const resp = await API.generateCandidates({
                content,
                notes,
                existing_descriptors: editingDescriptors,
                existing_test_queries: editingTestQueries
            });
            if (resp.candidates && resp.candidates.length) {
                const existing = new Set(editingCandidates.map(s => s.trim().toLowerCase()));
                const fresh = [];
                const seenNew = new Set();
                for (const c of resp.candidates) {
                    const k = c.trim().toLowerCase();
                    if (existing.has(k) || seenNew.has(k)) continue;
                    seenNew.add(k);
                    fresh.push(c);
                }
                const dupeCount = resp.candidates.length - fresh.length;
                if (fresh.length) {
                    editingCandidates.push(...fresh);
                    renderKQPanel();
                }
                if (dupeCount > 0) {
                    showToast(`Generated ${resp.candidates.length}, ${dupeCount} duplicates filtered, ${fresh.length} added.`, 'info');
                }
                if (!fresh.length && !dupeCount) {
                    showToast('No candidates generated.', 'warning');
                }
            } else {
                showToast('No candidates generated.', 'warning');
            }
        } catch (e) {
            showToast('Generate failed: ' + (e.message || e), 'error');
        } finally {
            $btn.prop('disabled', false);
            $loading.hide();
        }
    });
    $(document).on('click', '#btn-desc-sort', cycleDescSort);

    $(document).on('click', '#btn-add-descriptor', function () {
        const v = $('#form-descriptor-new').val().trim();
        if (!v) return;
        if (isDuplicateIn(editingDescriptors, v)) { showToast('Duplicate: already exists in Descriptors.', 'warning'); return; }
        editingDescriptors.push(v);
        $('#form-descriptor-new').val('');
        renderKQPanel();
    });
    $(document).on('click', '#btn-add-candidate', function () {
        const v = $('#form-candidate-new').val().trim();
        if (!v) return;
        if (isDuplicateIn(editingCandidates, v)) { showToast('Duplicate: already exists in Candidates.', 'warning'); return; }
        editingCandidates.push(v);
        $('#form-candidate-new').val('');
        renderKQPanel();
    });
    $(document).on('click', '#btn-add-test-query', function () {
        const v = $('#form-test-query-new').val().trim();
        if (!v) return;
        if (isDuplicateIn(editingTestQueries, v)) { showToast('Duplicate: already exists in Test Queries.', 'warning'); return; }
        editingTestQueries.push(v);
        $('#form-test-query-new').val('');
        renderKQPanel();
    });
    $(document).on('keydown', '#form-descriptor-new', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); $('#btn-add-descriptor').click(); }
    });
    $(document).on('keydown', '#form-candidate-new', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); $('#btn-add-candidate').click(); }
    });
    $(document).on('keydown', '#form-test-query-new', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); $('#btn-add-test-query').click(); }
    });

    $('#resource-list').on('click', '.resource-card', async function (e) {
        if ($(e.target).closest('.btn-delete, .btn-detail').length) return;
        const id = $(this).data('id');
        if (selectMode) {
            toggleSelection(id);
            return;
        }
        const r = await API.getResource(id);
        openModal(i18n.t('resources.edit_resource'), r);
    });
    $('#resource-list').on('click', '.btn-detail', async function (e) {
        e.stopPropagation();
        // Use attr() not data(): jQuery's .data() auto-coerces all-digit
        // strings (e.g. "5016") to Number, which then mismatches the string
        // r.id values in detailResources and findIndex returns -1 → the
        // page falls back to whatever selectDetail(0) showed.
        const id = $(this).attr('data-id');
        // Switch to Detail mode but skip the default selectDetail(0) that
        // enterDetailMode() would do — we'll select the requested resource
        // directly to avoid a double-fetch (and avoid the brief flash of
        // resource #0 before the real one loads).
        $('.view-toggle-btn').removeClass('active');
        $('.view-toggle-btn[data-mode="detail"]').addClass('active');
        await enterDetailMode({ initialId: id });
        setUrlState({ view: 'detail', id });
    });
    $('#resource-list').on('click', '.btn-delete', async function (e) {
        e.stopPropagation();
        const id = $(this).data('id');
        if (!await showConfirm('Delete this resource?')) return;
        await API.deleteResource(id);
        selectedIds.delete(id);
        updateBatchBar();
        loadTags();
        loadResources();
    });

    // Batch actions
    $('#btn-select-mode').on('click', function () {
        if (viewMode === 'detail') {
            showToast('Select mode is only available in Grid view', 'warning');
            return;
        }
        if (selectMode) {
            exitSelectMode();
        } else {
            enterSelectMode();
        }
    });
    $('#btn-batch-clear').on('click', clearSelection);

    // Stale filter
    $('#btn-stale-filter').on('click', function () {
        staleFilterActive = !staleFilterActive;
        $(this).toggleClass('active', staleFilterActive);
        loadResources();
    });
    $(document).on('click', '#stale-banner-toggle', function () {
        staleFilterActive = !staleFilterActive;
        $('#btn-stale-filter').toggleClass('active', staleFilterActive);
        loadResources();
    });

    // Low-yield descriptor pruning (Detail mode hint)
    $(document).on('click', '#btn-desc-highlight-zero', function () {
        // Briefly flash the zero-recall rows so the user can see what
        // would be removed. Don't auto-scroll — they're already looking
        // at the list.
        const zeroKeys = new Set(zeroRecallDescriptors().map(x => x.k));
        $('#form-descriptors-list .desc-input').each(function () {
            const v = ($(this).val() || '').trim();
            if (zeroKeys.has(v)) {
                $(this).closest('.form-kq-desc-row').addClass('desc-row-flash');
            }
        });
        setTimeout(() => $('.desc-row-flash').removeClass('desc-row-flash'), 1800);
    });
    $(document).on('click', '#btn-desc-remove-zero', async function () {
        const zeroes = zeroRecallDescriptors();
        if (!zeroes.length) return;
        const total = editingDescriptors.length;
        const remaining = total - zeroes.length;
        if (remaining < 1) {
            showToast(window.i18n ? window.i18n.t('resources.prune_keep_one') : 'Keep at least 1 descriptor', 'warning');
            return;
        }
        const msg = window.i18n
            ? window.i18n.tf('resources.prune_confirm', { n: zeroes.length })
            : `Remove ${zeroes.length} zero-recall descriptors?`;
        if (!await showConfirm(msg)) return;
        const drop = new Set(zeroes.map(x => x.k));
        editingDescriptors = editingDescriptors.filter(k => !drop.has(k));
        renderKQPanel();
        showToast(window.i18n
            ? window.i18n.tf('resources.prune_removed', { n: zeroes.length })
            : `Removed ${zeroes.length} descriptors. Don't forget to Save.`,
            'success');
    });
    $('#btn-batch-select-all').on('click', function () {
        $('#resource-list .resource-card').each(function () {
            const id = $(this).data('id');
            if (id == null) return;
            selectedIds.add(id);
            $(this).addClass('selected');
        });
        updateBatchBar();
    });

    // Batch delete
    $('#btn-batch-delete').on('click', async function () {
        if (!selectedIds.size) return;
        const count = selectedIds.size;
        if (!await showConfirm(i18n.tf('resources.confirm_delete_n', {n: count}))) return;
        try {
            const resp = await API.batchDeleteResources([...selectedIds]);
            showToast(`Deleted ${resp.deleted} resources`, 'success');
            exitSelectMode();
            loadTags();
            if (viewMode === 'detail') loadDetailList();
            else loadResources();
        } catch (e) {
            showToast(e.message, 'error');
        }
    });

    // Health panel toggle
    $(document).on('click', '#health-toggle', function () {
        $('#health-body').toggle();
        $(this).find('.health-arrow').toggleClass('collapsed', !$('#health-body').is(':visible'));
    });

    // Batch tags
    $('#btn-batch-tags').on('click', async function () {
        if (!selectedIds.size) return;
        const tags = await API.getTags();
        const $existing = $('#batch-tags-existing');
        $existing.html(tags.map(t => {
            const c = getTagColor(t);
            return `<span class="tag tag-clickable" data-tag="${escHtml(t)}" style="color:${c};border-color:${c};background:${c}1a;">${escHtml(t)}</span>`;
        }).join(''));
        $('#batch-tags-add-input').val('');
        $('#batch-tags-remove-input').val('');
        $('#batch-tags-popover').show();
    });
    $('#batch-tags-close').on('click', function () { $('#batch-tags-popover').hide(); });
    $('#batch-tags-existing').on('click', '.tag-clickable', function () {
        const t = $(this).data('tag');
        const $input = $('#batch-tags-add-input');
        const cur = $input.val().trim();
        const list = cur ? cur.split(',').map(s => s.trim()).filter(Boolean) : [];
        if (!list.includes(t)) {
            list.push(t);
            $input.val(list.join(', '));
        }
    });
    $('#btn-batch-tags-add').on('click', async function () {
        const tags = $('#batch-tags-add-input').val().split(',').map(t => t.trim()).filter(Boolean);
        if (!tags.length) { showToast('Enter at least one tag', 'warning'); return; }
        try {
            const resp = await API.batchUpdateTags([...selectedIds], tags, []);
            showToast(`Added tags to ${resp.updated} resources`, 'success');
            $('#batch-tags-popover').hide();
            exitSelectMode();
            loadTags();
            loadResources();
        } catch (e) {
            showToast(e.message, 'error');
        }
    });
    $('#btn-batch-tags-remove').on('click', async function () {
        const tags = $('#batch-tags-remove-input').val().split(',').map(t => t.trim()).filter(Boolean);
        if (!tags.length) { showToast('Enter at least one tag', 'warning'); return; }
        try {
            const resp = await API.batchUpdateTags([...selectedIds], [], tags);
            showToast(`Removed tags from ${resp.updated} resources`, 'success');
            $('#batch-tags-popover').hide();
            exitSelectMode();
            loadTags();
            loadResources();
        } catch (e) {
            showToast(e.message, 'error');
        }
    });

    // A/B test (triggered from detail mode candidates header)
    $(document).on('click', '#btn-ab-test', async function () {
        const id = $('#form-id').val();
        if (!id) { showToast('Save the resource first', 'warning'); return; }
        $('#ab-test-results').html(`<div style="color:var(--text-secondary);padding:16px;">${escHtml(i18n.t('resources.click_run_to_start'))}</div>`);
        $('#ab-test-modal').addClass('active');
    });
    $('#ab-test-close').on('click', function () { $('#ab-test-modal').removeClass('active'); });
    $('#btn-ab-test-run').on('click', async function () {
        const id = $('#form-id').val();
        if (!id) return;
        const topN = parseInt($('#ab-test-topn').val()) || 5;
        const $btn = $(this);
        const $loading = $('#ab-test-loading');
        $btn.prop('disabled', true); $loading.show();
        try {
            const resp = await API.abTestDescriptors(id, editingCandidates, topN);
            if (resp.error) {
                $('#ab-test-results').html(`<div style="padding:16px;color:var(--text-secondary);">${escHtml(resp.error)}</div>`);
                return;
            }
            renderABTestResults(resp);
            window._lastABResult = resp;  // stash for apply
        } catch (e) {
            showToast(e.message, 'error');
        } finally {
            $btn.prop('disabled', false); $loading.hide();
        }
    });

    // A/B Apply Group B
    $(document).on('click', '#btn-ab-apply', async function () {
        const resp = window._lastABResult;
        const id = $('#form-id').val();
        if (!resp || !id) return;
        if (!await showConfirm(`Replace this resource's descriptors with Group B (${resp.group_b.descriptors.length} items)? Current candidates will become the new descriptors.`)) return;
        try {
            // New descriptors = Group B's set; current descriptors → candidates (for reversal)
            const newDescriptors = resp.group_b.descriptors;
            const oldDescriptors = resp.group_a.descriptors;
            await API.updateResource(id, {
                descriptors: newDescriptors,
                candidates: oldDescriptors,
            });
            showToast('Replaced descriptors. Old descriptors moved to candidates.', 'success');
            $('#ab-test-modal').removeClass('active');
            // Refresh detail view
            if (viewMode === 'detail') {
                const r = await API.getResource(id);
                fillForm(r);
                loadResourceHealth(id);
            }
        } catch (e) {
            showToast(e.message, 'error');
        }
    });
    $('#btn-batch-generate').on('click', async function () {
        if (!selectedIds.size) return;
        const ids = [...selectedIds];
        const $btn = $(this);
        const $loading = $('#batch-loading');
        $btn.prop('disabled', true);
        $loading.show();
        try {
            const resp = await API.request('POST', '/api/batch_generate_candidates', { resource_ids: ids, count: 10 });
            const total = Object.keys(resp.results).length;
            const errors = Object.values(resp.results).filter(r => r.error).length;
            const msg = errors ? `Done: ${total - errors} succeeded, ${errors} failed.` : `Done: generated candidates for ${total} resources.`;
            showToast(msg, 'success');
            exitSelectMode();
            loadResources();
        } catch (e) {
            showToast('Batch generate failed: ' + (e.message || e), 'error');
        } finally {
            $btn.prop('disabled', false);
            $loading.hide();
        }
    });
});
