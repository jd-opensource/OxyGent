// --- 100 visual combos: 10 colors × 10 shapes ---
const COLORS = [
    '#6c63ff', '#42a5f5', '#66bb6a', '#ab47bc', '#ffa726',
    '#ef5350', '#26c6da', '#d4e157', '#8d6e63', '#ec407a',
];

const SHAPES = [
    { path: 'circle', size: 12 },
    { path: 'rect', size: 11 },
    { path: 'triangle', size: 14 },
    { path: 'diamond', size: 14 },
    { path: 'path://M-3,-2.5L3,2.5L3,-2.5L-3,2.5Z', size: 13 }, // bowtie
    { path: 'path://M0,-3L0.7,-0.9L3,-0.9L1.2,0.5L1.9,3L0,1.5L-1.9,3L-1.2,0.5L-3,-0.9L-0.7,-0.9Z', size: 14 }, // star
    { path: 'path://M-0.8,-3L0.8,-3L0.8,-0.8L3,-0.8L3,0.8L0.8,0.8L0.8,3L-0.8,3L-0.8,0.8L-3,0.8L-3,-0.8L-0.8,-0.8Z', size: 15 }, // plus
    { path: 'path://M0.0,-3.0L2.85,-0.93L1.76,2.43L-1.76,2.43L-2.85,-0.93Z', size: 13 }, // pentagon
    { path: 'path://M0,-1.5C0,-3,3,-3,3,-1C3,1,0,3,0,3C0,3,-3,1,-3,-1C-3,-3,0,-3,0,-1.5Z', size: 14 }, // heart
    { path: 'path://M-0.5,-3L1.5,-3L0,0L2,0L-1,3L0,0.5L-2,0.5Z', size: 16 }, // lightning
];

function getVisualStyle(index) {
    const colorIdx = index % COLORS.length;
    const shapeIdx = Math.floor(index / COLORS.length) % SHAPES.length;
    return {
        color: COLORS[colorIdx],
        shape: SHAPES[shapeIdx].path,
        size: SHAPES[shapeIdx].size,
        shapeIdx,
    };
}

// Render the same shape used by ECharts as an inline SVG icon.
// Shapes are either named primitives ('circle', 'rect', 'triangle', 'diamond')
// or 'path://<svg path data>' strings. Path data uses a roughly [-3, 3] coord
// box, which we map into a 14px viewBox.
function renderShapeSwatch(shape, color, sizePx = 14) {
    const vb = 8; // viewBox edge length; path coords ~[-3,3]
    let inner;
    if (shape === 'circle') {
        inner = `<circle cx="0" cy="0" r="2.6" fill="${color}"/>`;
    } else if (shape === 'rect') {
        inner = `<rect x="-2.4" y="-2.4" width="4.8" height="4.8" fill="${color}"/>`;
    } else if (shape === 'triangle') {
        inner = `<polygon points="0,-2.8 2.6,2 -2.6,2" fill="${color}"/>`;
    } else if (shape === 'diamond') {
        inner = `<polygon points="0,-3 2.8,0 0,3 -2.8,0" fill="${color}"/>`;
    } else if (typeof shape === 'string' && shape.startsWith('path://')) {
        const d = shape.slice('path://'.length);
        inner = `<path d="${d}" fill="${color}"/>`;
    } else {
        inner = `<circle cx="0" cy="0" r="2.6" fill="${color}"/>`;
    }
    return `<svg class="viz-indicator-svg" viewBox="-${vb/2} -${vb/2} ${vb} ${vb}" width="${sizePx}" height="${sizePx}" aria-hidden="true">${inner}</svg>`;
}

const DEFAULT_STYLE = { color: '#3a3a5c', shape: 'circle', size: 6 };

let vizChart = null;
let allResources = [];
let selectedIds = new Set();
// Stable style-slot per selected resource id. The slot drives color/shape via
// getVisualStyle(slot). Deselecting a resource only frees its slot — it does
// NOT renumber the surviving selections, so their legend/glyphs stay put.
let selectedStyleIdx = new Map();
let vizData = null;
let resourceSeriesMap = {};

function nextFreeStyleIdx() {
    const used = new Set(selectedStyleIdx.values());
    let i = 0;
    while (used.has(i)) i++;
    return i;
}

function selectResource(id) {
    if (selectedIds.has(id)) return;
    selectedIds.add(id);
    selectedStyleIdx.set(id, nextFreeStyleIdx());
}

function deselectResource(id) {
    if (!selectedIds.has(id)) return;
    selectedIds.delete(id);
    selectedStyleIdx.delete(id);
}

// --- Load resources list ---
async function loadResourceList() {
    try {
        const resp = await API.getResources(null, 1, 500);
        allResources = resp.items;
        renderResourceList();
    } catch (e) {
        console.error(e);
    }
}

function renderResourceList(filter = '') {
    const $list = $('#viz-resource-list');
    const lowerFilter = filter.toLowerCase();
    const filtered = lowerFilter
        ? allResources.filter(r => r.descriptors.some(k => k.toLowerCase().includes(lowerFilter)) || r.tags.some(t => t.toLowerCase().includes(lowerFilter)))
        : allResources;

    $list.html(filtered.map(r => {
        const isSelected = selectedIds.has(r.id);
        const styleIdx = isSelected ? (selectedStyleIdx.get(r.id) ?? 0) : -1;
        const style = isSelected ? getVisualStyle(styleIdx) : null;
        const indicator = style
            ? renderShapeSwatch(style.shape, style.color)
            : `<span class="viz-indicator viz-indicator-empty"></span>`;
        return `
            <div class="viz-resource-item ${isSelected ? 'selected' : ''}" data-id="${r.id}">
                ${indicator}
                <span class="viz-resource-name" title="${escHtml(r.name)}">${escHtml(r.name)}</span>
                <span class="viz-resource-keys-count">${r.descriptors.length}</span>
            </div>
        `;
    }).join(''));

    updateSelectedCount();
}

function getSelectedIndex(id) {
    return selectedStyleIdx.has(id) ? selectedStyleIdx.get(id) : -1;
}

function updateSelectedCount() {
    const suffix = (window.i18n ? window.i18n.t('insights.selected_count_suffix') : 'selected');
    $('#selected-count').text(`${selectedIds.size} ${suffix}`);
}

function toggleSelection(id) {
    if (selectedIds.has(id)) {
        deselectResource(id);
    } else {
        selectResource(id);
    }
    renderResourceList($('#resource-search').val());
    // Selection only changes which colors/shapes/series the chart paints —
    // the underlying 2D coordinates from the server haven't changed. So
    // re-render from the cached `vizData` instead of refetching (which
    // would re-run the t-SNE on the server and feel broken to the user
    // because the click effect would only land 5+ seconds later).
    if (vizData) {
        renderViz();
    } else {
        refreshViz();
    }
}

// --- Visualization ---
let queryDebounceTimer = null;
let nearestKeySet = new Set();

function initViz() {
    vizChart = echarts.init(document.getElementById('viz-chart'));
    window.addEventListener('resize', () => vizChart.resize());
}

// Cache pool stats so we don't hit the API every time we paint the
// loading hint. Refreshed at most once per refreshViz/onQueryProject.
let _vizStatsCache = { id: null, total: null, ts: 0 };

async function _fetchVectorCountForLoadingHint() {
    const pid = (typeof getPoolId === 'function') ? getPoolId() : '';
    if (!pid) return null;
    const fresh = _vizStatsCache.id === pid && (Date.now() - _vizStatsCache.ts) < 30000;
    if (fresh) return _vizStatsCache.total;
    try {
        const stats = await API.getPoolStats(pid);
        const total = stats && (stats.descriptor_count || 0) + (stats.test_query_count || 0);
        _vizStatsCache = { id: pid, total, ts: Date.now() };
        return total;
    } catch (e) {
        return null;
    }
}

function _setVizLoadingHint($el, count) {
    const t = (k, fb) => (window.i18n ? window.i18n.t(k) : fb);
    if (typeof count === 'number' && count > 0) {
        const tpl = (window.i18n && window.i18n.tf)
            ? window.i18n.tf('viz.computing_with_count', { n: count.toLocaleString() })
            : null;
        $el.text(tpl || `Computing TSNE for ${count.toLocaleString()} vectors…`);
    } else {
        $el.text(t('generic.computing', 'Computing...'));
    }
}

async function refreshViz() {
    const query = $('#viz-query').val().trim() || null;
    const $loading = $('#viz-loading');
    try {
        // Paint a count-aware hint so the user has a sense of how long the
        // TSNE will take. Stats fetch is fast and cached.
        $loading.show();
        const count = await _fetchVectorCountForLoadingHint();
        _setVizLoadingHint($loading, count);
        vizData = await API.getVisualization(2, query);
        renderViz();
    } catch (e) {
        console.error('Visualization error:', e);
    } finally {
        $loading.hide();
    }
}

async function onQueryInput() {
    const query = $('#viz-query').val().trim();
    $('#btn-clear-query').toggle(!!query);
    if (!query) {
        clearQuery();
        return;
    }
    const topK = parseInt($('#topk-slider').val());
    try {
        const [, nearestResp] = await Promise.all([
            (async () => { vizData = await API.getVisualization(2, query); })(),
            API.nearestDescriptors(query, topK),
        ]);
        nearestKeySet = new Set(nearestResp.results.map(r => `${r.resource_id}::${r.descriptor}`));
        renderViz();
    } catch (e) {
        console.error('Query error:', e);
    }
}

function clearQuery() {
    $('#viz-query').val('');
    $('#btn-clear-query').hide();
    nearestKeySet.clear();
    refreshViz();
}

async function onQueryProject() {
    const query = $('#viz-query').val().trim() || null;
    const topK = parseInt($('#topk-slider').val());
    const $loading = $('#viz-loading');
    $loading.show();
    try {
        const count = await _fetchVectorCountForLoadingHint();
        _setVizLoadingHint($loading, count);
        vizData = await API.getVisualization(2, query);
        if (query) {
            const nearestResp = await API.nearestDescriptors(query, topK);
            nearestKeySet = new Set(nearestResp.results.map(r => `${r.resource_id}::${r.descriptor}`));
        } else {
            nearestKeySet.clear();
        }
        renderViz();
    } catch (e) {
        console.error('Project error:', e);
    } finally {
        $loading.hide();
    }
}

function debounceQuery() {
    clearTimeout(queryDebounceTimer);
    queryDebounceTimer = setTimeout(onQueryInput, 300);
}

function renderViz() {
    if (!vizData || !vizData.points.length) {
        vizChart.setOption({
            title: { show: false },
            series: []
        }, true);
        // Show Getting Started overlay when the pool is empty.
        showGettingStarted(true);
        return;
    }
    showGettingStarted(false);
    render2D(vizData);
}

function showGettingStarted(show) {
    const $gs = $('#getting-started');
    if (!$gs.length) return;
    $gs.css('display', show ? 'flex' : 'none');
    if (show) updateGettingStartedSteps();
}

async function updateGettingStartedSteps() {
    // Step 1: pool exists & selected
    const pid = (typeof getPoolId === 'function') ? getPoolId() : null;
    if (pid) {
        $('#gs-step-1').addClass('gs-step-done');
        $('#gs-step-1-status').html('✓');
    } else {
        $('#gs-step-1').removeClass('gs-step-done');
        $('#gs-step-1-status').html('');
    }
    // Step 2: any resources?
    let hasResources = false;
    try {
        const resp = await API.getResources(null, 1, 1);
        hasResources = resp && resp.total > 0;
    } catch (e) { /* pool may be missing — handled by step 1 */ }
    if (hasResources) {
        $('#gs-step-2').addClass('gs-step-done');
        $('#gs-step-2-status').html('✓');
    } else {
        $('#gs-step-2').removeClass('gs-step-done');
        $('#gs-step-2-status').html('');
    }
    // Step 3 stays open (we can't tell from here whether the user has tried Recall).
}

function render2D(data) {
    const showDescriptors = $('#chk-descriptors').is(':checked');
    const showTestQueries = $('#chk-test-queries').is(':checked');
    const compareMode = $('#chk-compare-mode').is(':checked');

    const groups = {};
    let queryPoint = null;

    // Compute fixed axis bounds from all points
    let xMin = Infinity, xMax = -Infinity, yMin = Infinity, yMax = -Infinity;
    data.points.forEach(p => {
        if (p.x < xMin) xMin = p.x;
        if (p.x > xMax) xMax = p.x;
        if (p.y < yMin) yMin = p.y;
        if (p.y > yMax) yMax = p.y;
        if (p.resource_id === '__query__') {
            queryPoint = p;
        } else {
            // Filter by type checkboxes
            if (p.vec_type === 'descriptor' && !showDescriptors) return;
            if (p.vec_type === 'test_query' && !showTestQueries) return;
            if (!groups[p.resource_id]) groups[p.resource_id] = [];
            groups[p.resource_id].push(p);
        }
    });
    const xPad = (xMax - xMin) * 0.05 || 1;
    const yPad = (yMax - yMin) * 0.05 || 1;

    const series = [];
    resourceSeriesMap = {};

    const isNearest = (rid, descriptor) => nearestKeySet.has(`${rid}::${descriptor}`);

    // --- Compare mode: color by vec_type, ignore selection ---
    if (compareMode) {
        const descData = [];
        const tqData = [];
        data.points.forEach(p => {
            if (p.resource_id === '__query__') return;
            const item = { value: [p.x, p.y], _meta: p };
            if (p.vec_type === 'descriptor' && showDescriptors) descData.push(item);
            if (p.vec_type === 'test_query' && showTestQueries) tqData.push(item);
        });
        if (descData.length) {
            series.push({
                name: 'Descriptors',
                type: 'scatter',
                data: descData,
                symbol: 'circle',
                symbolSize: 10,
                itemStyle: { color: '#42a5f5', opacity: 0.7 },
                emphasis: { scale: 1.8 },
                z: 1,
            });
        }
        if (tqData.length) {
            series.push({
                name: 'Test Queries',
                type: 'scatter',
                data: tqData,
                symbol: 'diamond',
                symbolSize: 10,
                itemStyle: { color: '#ffa726', opacity: 0.7 },
                emphasis: { scale: 1.8 },
                z: 1,
            });
        }
        if (queryPoint) {
            series.push({
                name: 'Query',
                type: 'scatter',
                data: [{ value: [queryPoint.x, queryPoint.y], _meta: queryPoint }],
                symbol: 'path://M0.0,-3.0L0.85,-0.85L3.0,0.0L0.85,0.85L0.0,3.0L-0.85,0.85L-3.0,0.0L-0.85,-0.85Z',
                symbolSize: 24,
                itemStyle: { color: '#ffffff', shadowBlur: 10, shadowColor: 'rgba(255,255,255,0.6)' },
                z: 6,
            });
        }
        vizChart.setOption({
            title: { show: false },
            tooltip: {
                formatter(params) {
                    const m = params.data._meta;
                    if (!m) return '';
                    const typeLabel = m.vec_type === 'descriptor' ? '[D]' : '[TQ]';
                    return `${typeLabel} <b>${escHtml(m.descriptor)}</b><br/>Tags: ${m.tags && m.tags.length ? m.tags.join(', ') : '-'}`;
                }
            },
            legend: { show: true, bottom: 4, textStyle: { color: '#a0a0b8', fontSize: 11 } },
            grid: { left: 30, right: 30, top: 20, bottom: 30, containLabel: false },
            xAxis: { show: false, type: 'value', min: xMin - xPad, max: xMax + xPad },
            yAxis: { show: false, type: 'value', min: yMin - yPad, max: yMax + yPad },
            animation: false,
            series
        }, true);
        return;
    }

    // --- Normal mode ---
    // Unselected points: split into normal (gray) and nearest (white highlight)
    const unselectedData = [];
    const nearestData = [];

    Object.entries(groups).forEach(([rid, points]) => {
        if (selectedIds.has(rid)) return;
        const startIdx = unselectedData.length;
        let normalCount = 0;
        points.forEach(p => {
            if (isNearest(rid, p.descriptor)) {
                nearestData.push({ value: [p.x, p.y], _meta: p });
            } else {
                unselectedData.push({ value: [p.x, p.y], _meta: p, _rid: rid });
                normalCount++;
            }
        });
        if (normalCount > 0) {
            resourceSeriesMap[rid] = { seriesIndex: 0, dataIndices: Array.from({length: normalCount}, (_, i) => startIdx + i) };
        }
    });

    if (unselectedData.length) {
        series.push({
            name: 'Unselected',
            type: 'scatter',
            data: unselectedData,
            symbolSize: DEFAULT_STYLE.size,
            symbol: DEFAULT_STYLE.shape,
            itemStyle: { color: DEFAULT_STYLE.color, opacity: 0.4 },
            emphasis: { itemStyle: { color: '#ffa726', opacity: 1, borderColor: '#fff', borderWidth: 2 }, scale: 2.5 },
            z: 1,
        });
    }

    // Nearest vectors (unselected): white + glow
    if (nearestData.length) {
        series.push({
            name: 'Nearest Keys',
            type: 'scatter',
            data: nearestData,
            symbol: 'circle',
            symbolSize: 18,
            itemStyle: { color: '#ffffff', borderColor: '#ffffff', borderWidth: 2, shadowBlur: 12, shadowColor: 'rgba(255,255,255,0.8)' },
            emphasis: { scale: 1.3 },
            z: 5,
        });
    }

    // Selected points: one series per resource (only show filtered types).
    // Style index comes from the per-resource stable slot — so deselecting one
    // resource does NOT shuffle colors/shapes for the rest.
    for (const rid of selectedIds) {
        const points = groups[rid];
        if (!points) continue;
        const styleIdx = selectedStyleIdx.get(rid) ?? 0;
        const style = getVisualStyle(styleIdx);
        // Coerce rid to string so type-mismatch (number vs string id from
        // mixed JSON imports) doesn't break either the lookup or the
        // fallback name slice.
        const ridStr = String(rid);
        const resource = allResources.find(r => String(r.id) === ridStr);
        const name = resource ? resource.name : ridStr.slice(0, 8);
        const seriesIndex = series.length;

        series.push({
            name: name,
            type: 'scatter',
            data: points.map(p => {
                const hit = isNearest(rid, p.descriptor);
                return {
                    value: [p.x, p.y],
                    symbol: style.shape,
                    symbolSize: hit ? style.size + 4 : style.size,
                    _meta: p,
                    itemStyle: hit
                        ? { color: style.color, borderColor: '#ffffff', borderWidth: 3, shadowBlur: 12, shadowColor: 'rgba(255,255,255,0.8)' }
                        : undefined,
                };
            }),
            symbol: style.shape,
            symbolSize: style.size,
            itemStyle: { color: style.color },
            emphasis: { itemStyle: { borderColor: '#fff', borderWidth: 2 }, scale: 1.8 },
            z: 2,
        });
        resourceSeriesMap[rid] = { seriesIndex, dataIndices: points.map((_, i) => i) };
    }

    // Query point
    if (queryPoint) {
        series.push({
            name: 'Query',
            type: 'scatter',
            data: [{ value: [queryPoint.x, queryPoint.y], _meta: queryPoint }],
            symbol: 'path://M0.0,-3.0L0.85,-0.85L3.0,0.0L0.85,0.85L0.0,3.0L-0.85,0.85L-3.0,0.0L-0.85,-0.85Z',
            symbolSize: 24,
            itemStyle: { color: '#ffffff', shadowBlur: 10, shadowColor: 'rgba(255,255,255,0.6)' },
            z: 6,
        });
    }

    vizChart.setOption({
        title: { show: false },
        tooltip: {
            formatter(params) {
                const m = params.data._meta;
                if (!m) return '';
                const typeLabel = m.vec_type === 'descriptor' ? '[D]' : m.vec_type === 'test_query' ? '[TQ]' : '';
                const tags = m.tags && m.tags.length ? m.tags.join(', ') : '-';
                return `${typeLabel} <b>${escHtml(m.descriptor)}</b><br/>Tags: ${tags}`;
            }
        },
        legend: { show: false },
        grid: { left: 30, right: 30, top: 20, bottom: 20, containLabel: false },
        xAxis: { show: false, type: 'value', min: xMin - xPad, max: xMax + xPad },
        yAxis: { show: false, type: 'value', min: yMin - yPad, max: yMax + yPad },
        animation: false,
        series
    }, true);
    // Always start the new chart with no emphasis painted on any point.
    vizChart.dispatchAction({ type: 'downplay' });
}

// --- Highlight on hover ---
function highlightResource(rid) {
    if (!vizChart || !resourceSeriesMap[rid]) return;
    const info = resourceSeriesMap[rid];
    info.dataIndices.forEach(idx => {
        vizChart.dispatchAction({ type: 'highlight', seriesIndex: info.seriesIndex, dataIndex: idx });
    });
}

function downplayResource(rid) {
    if (!vizChart || !resourceSeriesMap[rid]) return;
    const info = resourceSeriesMap[rid];
    info.dataIndices.forEach(idx => {
        vizChart.dispatchAction({ type: 'downplay', seriesIndex: info.seriesIndex, dataIndex: idx });
    });
}

function clearAllHighlights() {
    if (!vizChart) return;
    vizChart.dispatchAction({ type: 'downplay' });
}

// --- Events ---
$(function () {
    initViz();
    waitForPool().then(() => { if (getPoolId()) loadResourceList().then(() => refreshViz()); });

    $('#viz-resource-list').on('click', '.viz-resource-item', function () {
        // Use attr() rather than data() — jQuery's .data() auto-coerces
        // all-numeric strings to Number, which would mismatch the string
        // ids stored in `selectedIds` and silently break the selection.
        const id = $(this).attr('data-id');
        // Clicking causes the chart series to be rebuilt (the clicked
        // resource moves into its own series, and the indices of every
        // other point in series 0 shift). Any emphasis state painted by
        // the prior hover would land on the wrong points after rebuild,
        // so clear everything before re-rendering.
        clearAllHighlights();
        toggleSelection(id);
    });

    $('#viz-resource-list').on('mouseenter', '.viz-resource-item', function () {
        highlightResource($(this).attr('data-id'));
    });

    $('#viz-resource-list').on('mouseleave', '.viz-resource-item', function () {
        downplayResource($(this).attr('data-id'));
    });

    $('#resource-search').on('input', function () {
        renderResourceList($(this).val());
    });

    $('#btn-select-all').on('click', function () {
        const filter = $('#resource-search').val().toLowerCase();
        const filtered = filter
            ? allResources.filter(r => r.descriptors.some(k => k.toLowerCase().includes(filter)) || r.tags.some(t => t.toLowerCase().includes(filter)))
            : allResources;
        filtered.forEach(r => {
            selectResource(r.id);
        });
        renderResourceList($('#resource-search').val());
        // Coordinates unchanged → repaint from cache instead of refetching.
        if (vizData) renderViz(); else refreshViz();
    });

    $('#btn-deselect-all').on('click', function () {
        selectedIds.clear();
        selectedStyleIdx.clear();
        renderResourceList($('#resource-search').val());
        if (vizData) renderViz(); else refreshViz();
    });

    $('#viz-query').on('input', debounceQuery);
    $('#viz-query').on('keydown', function (e) {
        if (e.key === 'Enter') {
            e.preventDefault();
            onQueryProject();
        }
    });
    $('#btn-clear-query').on('click', clearQuery);
    $('#btn-project').on('click', onQueryProject);

    // Getting Started: one-click import of sample tools
    $('#gs-import-sample').on('click', async function () {
        const $btn = $(this);
        const orig = $btn.html();
        $btn.prop('disabled', true).html('Importing...');
        try {
            const resp = await API.importSampleResources();
            showToast(`Imported ${resp.created} sample tools.`, 'success');
            await loadResourceList();
            await refreshViz();
        } catch (e) {
            showToast('Import failed: ' + (e.message || e), 'error');
            $btn.prop('disabled', false).html(orig);
        }
    });
    $('#topk-slider').on('input', function () {
        $('#topk-value').text(this.value);
        debounceQuery();
    });

    // Type filter & compare mode
    $('#chk-descriptors, #chk-test-queries, #chk-compare-mode').on('change', function () {
        if (vizData) renderViz();
    });

    // ===== Insights tabs (Vector Map / Production) =====
    let prodChartVolume = null;
    let prodChartScores = null;
    let prodLoadedOnce = false;
    let gapsLoadedOnce = false;
    let lastGapsPayload = null;

    function activateInsightsTab(tab) {
        $('.insights-tab').removeClass('active').filter(`[data-tab="${tab}"]`).addClass('active');
        $('.insights-pane').hide();
        $(`.insights-pane[data-pane="${tab}"]`).css('display', 'flex');
        if (tab === 'production' && !prodLoadedOnce) {
            prodLoadedOnce = true;
            loadProductionStats();
        }
        if (tab === 'gaps' && !gapsLoadedOnce) {
            gapsLoadedOnce = true;
            loadCoverageGaps();
        }
        if (tab === 'production') {
            // Resize charts after they become visible.
            setTimeout(() => {
                if (prodChartVolume) prodChartVolume.resize();
                if (prodChartScores) prodChartScores.resize();
            }, 50);
        } else if (tab === 'map') {
            setTimeout(() => vizChart && vizChart.resize(), 50);
        }
    }

    $('.insights-tabs').on('click', '.insights-tab', function () {
        activateInsightsTab($(this).data('tab'));
    });

    async function loadProductionStats() {
        const $loading = $('#prod-loading');
        $loading.show();
        try {
            const windowHours = parseInt($('#prod-window').val(), 10) || 24;
            const threshold = parseFloat($('#prod-threshold').val()) || 0.5;
            const endpointId = $('#prod-endpoint').val() || '';
            const stats = await API.getRecallStats({
                window_hours: windowHours,
                bucket_minutes: windowHours <= 6 ? 15 : (windowHours <= 24 ? 60 : 240),
                low_confidence_threshold: threshold,
                endpoint_id: endpointId || undefined,
            });
            // Refresh endpoint dropdown from the server's by_endpoint
            // breakdown. Done here (not on tab activation) so the
            // dropdown reflects the active window — endpoints with no
            // traffic in the last 1h won't appear if the window is 1h.
            renderEndpointPicker(stats.by_endpoint || [], endpointId);
            renderProductionStats(stats);
            // Refresh clusters whenever the underlying stats change so
            // the user doesn't see a stale list when they tweak the
            // window/threshold/endpoint.
            if (lowConfMode === 'clustered') {
                loadLowConfClusters();
            }
        } catch (e) {
            showToast('Failed to load stats: ' + (e.message || e), 'error');
        } finally {
            $loading.hide();
        }
    }

    function renderEndpointPicker(byEndpoint, currentValue) {
        const $sel = $('#prod-endpoint');
        // Preserve the user's selection across refreshes.
        const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
        const allLabel = t('insights.endpoint_all');
        const opts = [`<option value="">${escHtml(allLabel)}</option>`];
        byEndpoint.forEach(b => {
            opts.push(`<option value="${escHtml(b.id)}">${escHtml(b.name || b.id)} (${b.count})</option>`);
        });
        $sel.html(opts.join(''));
        // Re-apply selection if the picked endpoint still exists in the
        // current window; otherwise fall back to "All endpoints".
        if (currentValue && byEndpoint.some(b => b.id === currentValue)) {
            $sel.val(currentValue);
        } else {
            $sel.val('');
        }
    }

    function fmtMs(v) {
        if (v == null) return '—';
        if (v < 1) return v.toFixed(2) + ' ms';
        if (v < 1000) return v.toFixed(1) + ' ms';
        return (v / 1000).toFixed(2) + ' s';
    }
    function fmtQps(v) {
        if (!v) return '0';
        if (v < 0.01) return v.toFixed(4) + '/s';
        if (v < 1) return v.toFixed(3) + '/s';
        return v.toFixed(2) + '/s';
    }

    function renderProductionStats(stats) {
        $('#prod-m-total').text(stats.total);
        $('#prod-m-qps').text(fmtQps(stats.qps_avg));
        $('#prod-m-p50').text(fmtMs(stats.latency.p50));
        $('#prod-m-p95').text(fmtMs(stats.latency.p95));
        $('#prod-m-p99').text(fmtMs(stats.latency.p99));
        $('#prod-m-lowconf').text(stats.low_confidence.length);

        // Volume chart
        if (!prodChartVolume) {
            prodChartVolume = echarts.init(document.getElementById('prod-chart-volume'));
            window.addEventListener('resize', () => prodChartVolume && prodChartVolume.resize());
        }
        const seriesData = (stats.series || []).map(b => [b.start, b.count]);
        prodChartVolume.setOption({
            grid: { left: 40, right: 16, top: 16, bottom: 28 },
            tooltip: { trigger: 'axis', formatter: p => {
                const it = p[0];
                return `${new Date(it.value[0]).toLocaleString()}<br/><b>${it.value[1]}</b> queries`;
            }},
            xAxis: {
                type: 'time',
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
                data: seriesData,
                itemStyle: { color: '#6c63ff', opacity: 0.85 },
            }],
        }, true);

        // Score histogram
        if (!prodChartScores) {
            prodChartScores = echarts.init(document.getElementById('prod-chart-scores'));
            window.addEventListener('resize', () => prodChartScores && prodChartScores.resize());
        }
        const histLabels = ['0.0–0.1','0.1–0.2','0.2–0.3','0.3–0.4','0.4–0.5','0.5–0.6','0.6–0.7','0.7–0.8','0.8–0.9','0.9–1.0'];
        const histColors = histLabels.map((_, i) => i < 5 ? '#ef5350' : (i < 7 ? '#ffa726' : '#66bb6a'));
        prodChartScores.setOption({
            grid: { left: 40, right: 16, top: 16, bottom: 36 },
            tooltip: { trigger: 'axis' },
            xAxis: {
                type: 'category',
                data: histLabels,
                axisLabel: { color: '#a0a0b8', fontSize: 10, rotate: 30 },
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
                data: (stats.score_histogram || []).map((v, i) => ({ value: v, itemStyle: { color: histColors[i] } })),
            }],
        }, true);

        renderByEndpointBar(stats.by_endpoint || []);
        // Default to clustered when there's lowconf data; only show the
        // toggle as "active" so the user can flip to flat if they want.
        if (lowConfMode === 'flat') {
            renderLowConfidenceQueue(stats.low_confidence);
        } else {
            // Clustered render is loaded by loadLowConfClusters() — kick
            // it off so the cards show up after the metrics paint.
            loadLowConfClusters();
        }
    }

    let prodChartByEndpoint = null;
    function renderByEndpointBar(byEndpoint) {
        const $wrap = $('#prod-by-endpoint');
        if (!byEndpoint || byEndpoint.length <= 1) {
            // One endpoint = the bar tells you nothing. Hide it to save vertical space.
            $wrap.hide();
            return;
        }
        $wrap.show();
        if (!prodChartByEndpoint) {
            prodChartByEndpoint = echarts.init(document.getElementById('prod-by-endpoint-bar'));
            window.addEventListener('resize', () => prodChartByEndpoint && prodChartByEndpoint.resize());
            prodChartByEndpoint.on('click', (params) => {
                const eid = (byEndpoint[params.dataIndex] || {}).id;
                if (!eid) return;
                $('#prod-endpoint').val(eid).trigger('change');
            });
        }
        prodChartByEndpoint.setOption({
            grid: { left: 8, right: 16, top: 4, bottom: 4, containLabel: true },
            tooltip: { trigger: 'axis', formatter: p => {
                const it = p[0]; return `${it.name}<br/><b>${it.value}</b> queries`;
            }},
            xAxis: {
                type: 'value',
                axisLabel: { color: '#a0a0b8', fontSize: 10 },
                splitLine: { lineStyle: { color: 'rgba(160,160,184,0.1)' } },
            },
            yAxis: {
                type: 'category',
                data: byEndpoint.map(b => b.name || b.id),
                axisLabel: { color: '#a0a0b8', fontSize: 10 },
                axisLine: { lineStyle: { color: '#3a3a5c' } },
            },
            series: [{
                type: 'bar',
                data: byEndpoint.map(b => b.count),
                itemStyle: { color: '#42a5f5' },
                label: { show: true, position: 'right', color: '#a0a0b8', fontSize: 10 },
            }],
        }, true);
        setTimeout(() => prodChartByEndpoint && prodChartByEndpoint.resize(), 50);
    }

    function renderLowConfidenceQueue(items) {
        const $list = $('#prod-lowconf-list');
        if (!items || !items.length) {
            const msg = (window.i18n ? window.i18n.t('insights.lowconf_empty')
                : 'No low-confidence queries in this window — your routing looks healthy.');
            $list.html(`<div class="empty-state" style="font-size:12px;">${escHtml(msg)}</div>`);
            return;
        }
        $list.html(items.map(it => {
            const score = it.top_score != null ? `${(it.top_score * 100).toFixed(1)}%` : '—';
            const top = it.top_result_name ? `routed to <strong>${escHtml(it.top_result_name)}</strong>` : 'no result';
            const ts = it.timestamp ? new Date(it.timestamp).toLocaleString() : '';
            return `
                <div class="prod-lowconf-row">
                    <div class="prod-lowconf-score" title="Top result similarity">${score}</div>
                    <div class="prod-lowconf-body">
                        <div class="prod-lowconf-query">"${escHtml(it.query || '')}"</div>
                        <div class="prod-lowconf-meta">${top} · ${ts}</div>
                    </div>
                    <a class="btn btn-sm btn-prod-replay" href="/recall.html?q=${encodeURIComponent(it.query || '')}" target="_blank" title="Replay this query">Replay ↗</a>
                </div>
            `;
        }).join(''));
    }

    $('#prod-window').on('change', loadProductionStats);
    $('#prod-threshold').on('input', function () {
        $('#prod-threshold-value').text(parseFloat(this.value).toFixed(2));
    });
    $('#prod-threshold').on('change', loadProductionStats);
    $('#prod-refresh').on('click', loadProductionStats);
    $('#prod-endpoint').on('change', loadProductionStats);

    // ===== Low-confidence cluster view =====
    let lowConfMode = 'clustered';   // 'flat' | 'clustered' — default groups
    let lastClusters = null;          // cache of latest clusters payload for re-render on lang change

    function setLowConfMode(mode) {
        lowConfMode = mode;
        $('#prod-lowconf-mode-flat').toggleClass('active', mode === 'flat');
        $('#prod-lowconf-mode-clustered').toggleClass('active', mode === 'clustered');
    }
    $('#prod-lowconf-mode-flat').on('click', () => {
        if (lowConfMode === 'flat') return;
        setLowConfMode('flat');
        // Re-fetch the recall stats so flat list shows the *current*
        // window/threshold/endpoint without staleness.
        loadProductionStats();
    });
    $('#prod-lowconf-mode-clustered').on('click', () => {
        if (lowConfMode === 'clustered') return;
        setLowConfMode('clustered');
        loadLowConfClusters();
    });

    async function loadLowConfClusters() {
        const pid = getPoolId();
        if (!pid) return;
        const $list = $('#prod-lowconf-list');
        const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
        $list.html(`<div class="empty-state form-kq-hint">${escHtml(t('insights.lowconf_clustering'))}</div>`);
        try {
            const windowHours = parseInt($('#prod-window').val(), 10) || 24;
            const threshold = parseFloat($('#prod-threshold').val()) || 0.5;
            const endpointId = $('#prod-endpoint').val() || '';
            const params = new URLSearchParams();
            params.set('pool_id', pid);
            params.set('window_hours', windowHours);
            params.set('low_confidence_threshold', threshold);
            if (endpointId) params.set('endpoint_id', endpointId);
            const _r = await fetch(`/api/recall_stats/lowconf_clusters?${params}`);
            if (!_r.ok) throw new Error(`${_r.status} lowconf clusters failed`);
            const data = await _r.json();
            lastClusters = data;
            renderLowConfClusters(data);
        } catch (e) {
            $list.html(`<div class="empty-state form-kq-hint">${escHtml((window.i18n ? window.i18n.t('insights.lowconf_failed') : 'Cluster failed') + ': ' + (e.message || e))}</div>`);
        }
    }

    function renderLowConfClusters(data) {
        const $list = $('#prod-lowconf-list');
        const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
        const tf = window.i18n ? window.i18n.tf.bind(window.i18n) : (k, v) => k + JSON.stringify(v);
        const clusters = data.clusters || [];
        if (!clusters.length) {
            const empty = window.i18n
                ? window.i18n.t('insights.lowconf_empty')
                : 'No low-confidence queries in this window — your routing looks healthy.';
            $list.html(`<div class="empty-state">${escHtml(empty)}</div>`);
            return;
        }
        const meta = `<div class="prod-lowconf-meta">${escHtml(tf('insights.lowconf_cluster_meta', {
            n: clusters.length, total: data.lowconf_count || 0,
        }))}</div>`;
        $list.html(meta + clusters.map((c, i) => renderClusterCard(c, i)).join(''));
    }

    function renderClusterCard(c, idx) {
        const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
        const tf = window.i18n ? window.i18n.tf.bind(window.i18n) : (k, v) => k + JSON.stringify(v);
        const sug = c.suggested_resource;
        const memberCount = c.size + (c.members_truncated ? '+' : '');
        const sugLabel = sug
            ? `<span class="prod-cluster-suggested" title="${escHtml(t('insights.lowconf_suggest_title'))}">→ <strong>${escHtml(sug.name)}</strong> ${escHtml(tf('insights.lowconf_suggest_share', { pct: Math.round(sug.share * 100) }))}</span>`
            : `<span class="prod-cluster-no-suggest">${escHtml(t('insights.lowconf_no_suggest'))}</span>`;
        const avgPct = (c.avg_top_score * 100).toFixed(1) + '%';
        const headRow = `
            <div class="prod-cluster-head">
                <span class="prod-cluster-rank">#${idx + 1}</span>
                <span class="prod-cluster-size" title="${escHtml(t('insights.lowconf_cluster_size_title'))}">${memberCount}× </span>
                <span class="prod-cluster-rep">"${escHtml(c.rep_query)}"</span>
                <span class="prod-cluster-score" title="${escHtml(t('insights.lowconf_avg_score_title'))}">avg ${avgPct}</span>
                <span class="opt-panel-spacer"></span>
                ${sugLabel}
            </div>`;
        const memberRows = (c.members || []).map(m => `
            <div class="prod-cluster-member">
                <span class="prod-cluster-member-score">${(m.top_score * 100).toFixed(1)}%</span>
                <span class="prod-cluster-member-q">"${escHtml(m.query)}"</span>
                ${m.top_resource_name ? `<span class="prod-cluster-member-target">→ ${escHtml(m.top_resource_name)}</span>` : ''}
                <a class="btn btn-sm prod-cluster-member-replay" href="/recall.html?q=${encodeURIComponent(m.query)}" target="_blank">${escHtml(t('insights.lowconf_replay'))}</a>
            </div>`).join('');
        const actions = sug
            ? `<div class="prod-cluster-actions">
                <button class="btn btn-sm btn-primary prod-cluster-add-tq" data-rid="${escHtml(sug.id)}" data-rname="${escHtml(sug.name)}" data-query="${escHtml(c.rep_query)}">${escHtml(tf('insights.lowconf_add_tq', { name: sug.name }))}</button>
                <a class="btn btn-sm btn-ai" href="/resources.html?ai_draft_idea=${encodeURIComponent(c.rep_query)}">${escHtml(t('insights.lowconf_draft'))}</a>
            </div>`
            : `<div class="prod-cluster-actions">
                <a class="btn btn-sm btn-ai" href="/resources.html?ai_draft_idea=${encodeURIComponent(c.rep_query)}">${escHtml(t('insights.lowconf_draft'))}</a>
            </div>`;
        return `
            <div class="prod-cluster-card" data-idx="${idx}">
                ${headRow}
                <div class="prod-cluster-members">${memberRows}</div>
                ${actions}
            </div>`;
    }

    // Per-cluster "Add as test query to <suggested resource>" — pure
    // attribution (it's a test query, never a descriptor) so the patch
    // tray + auto-pilot guarantees still hold.
    $(document).on('click', '.prod-cluster-add-tq', async function () {
        const $btn = $(this).prop('disabled', true);
        const rid = $btn.data('rid');
        const query = $btn.data('query');
        const rname = $btn.data('rname');
        try {
            await API.addTestQueries(rid, [query]);
            const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
            const tf = window.i18n ? window.i18n.tf.bind(window.i18n) : (k, v) => k + JSON.stringify(v);
            showToast(tf('insights.lowconf_added', { name: rname }), 'success');
            $btn.closest('.prod-cluster-card').addClass('prod-cluster-resolved');
            $btn.text(t('insights.lowconf_added_btn'));
        } catch (e) {
            showToast((e && e.message) || 'Add failed', 'error');
            $btn.prop('disabled', false);
        }
    });

    // ===== Coverage Gaps tab =====
    async function loadCoverageGaps(forceRefresh) {
        const pid = getPoolId();
        if (!pid) return;
        const days = parseInt($('#gaps-window').val()) || 7;
        const $loading = $('#gaps-loading');
        const $list = $('#gaps-list');
        $loading.show();
        $list.html(`<div class="empty-state">${escHtml(window.i18n ? window.i18n.t('insights.gaps_computing') : 'Scanning recent traffic…')}</div>`);
        try {
            const data = await API.getCoverageGaps(pid, days, { refresh: !!forceRefresh, limit: 30 });
            lastGapsPayload = data;
            renderGaps(data);
        } catch (e) {
            $list.html(`<div class="empty-state">${escHtml((window.i18n ? window.i18n.t('insights.gaps_failed') : 'Coverage scan failed') + ': ' + (e.message || e))}</div>`);
        } finally {
            $loading.hide();
        }
    }

    function renderGaps(data) {
        const $list = $('#gaps-list');
        const $meta = $('#gaps-meta');
        const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
        const tf = window.i18n ? window.i18n.tf.bind(window.i18n) : (k, v) => k + JSON.stringify(v);
        const total = data.total_production_queries || 0;
        const cov = data.weighted_coverage;
        const gaps = data.gap_clusters || [];
        const cacheTag = data.from_cache
            ? ` · <span class="gaps-cache-tag" title="${escHtml(t('insights.gaps_cache_title'))}">cached</span>`
            : '';
        $meta.html(`${escHtml(tf('insights.gaps_meta', {
            total,
            coverage: (cov == null ? '—' : (cov * 100).toFixed(1) + '%'),
            n: gaps.length,
        }))}${cacheTag}`);
        if (!gaps.length) {
            if (total === 0) {
                $list.html(`<div class="empty-state-onboarding">
                    <div class="empty-state-icon">📡</div>
                    <div class="empty-state-title">${escHtml(t('insights.gaps_no_traffic_title'))}</div>
                    <div class="empty-state-hint">${escHtml(t('insights.gaps_no_traffic_hint'))}</div>
                </div>`);
            } else {
                $list.html(`<div class="empty-state-onboarding">
                    <div class="empty-state-icon">✅</div>
                    <div class="empty-state-title">${escHtml(t('insights.gaps_no_gaps_title'))}</div>
                    <div class="empty-state-hint">${escHtml(t('insights.gaps_no_gaps_hint'))}</div>
                </div>`);
            }
            return;
        }
        $list.html(gaps.map((g, i) => renderGapRow(g, i)).join(''));
    }

    function renderGapRow(g, idx) {
        const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
        const members = (g.members || []).slice(0, 5);
        const moreCount = Math.max(0, (g.members || []).length - members.length);
        const draftIdea = encodeURIComponent(g.suggested_new_resource && g.suggested_new_resource.what_it_should_do
            ? g.suggested_new_resource.what_it_should_do
            : (g.rep_query || ''));
        const recallHref = `/recall.html?q=${encodeURIComponent(g.rep_query || '')}`;
        const draftHref = `/resources.html?ai_draft_idea=${draftIdea}`;
        return `
            <div class="gap-card" data-idx="${idx}">
                <div class="gap-card-head">
                    <span class="gap-rank">#${idx + 1}</span>
                    <span class="gap-freq" title="${escHtml(t('insights.gaps_freq_title'))}">${escHtml(String(g.frequency || 0))}× </span>
                    <span class="gap-rep">"${escHtml(g.rep_query || '')}"</span>
                    <span class="opt-panel-spacer"></span>
                    <a class="btn btn-sm" href="${recallHref}" target="_blank">${escHtml(t('insights.gaps_replay'))}</a>
                    <a class="btn btn-sm btn-ai" href="${draftHref}">${escHtml(t('insights.gaps_draft'))}</a>
                </div>
                ${members.length ? `<div class="gap-members">
                    ${members.map(m => `<span class="gap-member">${escHtml(m)}</span>`).join('')}
                    ${moreCount > 0 ? `<span class="gap-member-more">+${moreCount} more</span>` : ''}
                </div>` : ''}
            </div>
        `;
    }

    $('#gaps-window').on('change', () => loadCoverageGaps());
    $('#gaps-refresh').on('click', () => loadCoverageGaps(true));

    // Re-render dynamic text on language switch.
    document.addEventListener('oxysourcing:lang-change', function () {
        updateSelectedCount();
        // If the production tab has been loaded once, re-fetch so the
        // low-confidence empty message + any future dynamic text refresh.
        if (prodLoadedOnce) loadProductionStats();
        if (gapsLoadedOnce && lastGapsPayload) renderGaps(lastGapsPayload);
        if (lowConfMode === 'clustered' && lastClusters) renderLowConfClusters(lastClusters);
    });
});
