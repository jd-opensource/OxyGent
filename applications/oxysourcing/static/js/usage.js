// LLM usage dashboard. Same data + chart as the inline panel that
// previously lived inside prompts.html — moved here to give the prompts
// page back its full vertical real estate, and so this dashboard has room
// to grow (per-endpoint, per-pool, per-feature breakdowns coming later).

let usageChart = null;
let lastUsage = null;

function fmtNum(n) {
    if (n == null || isNaN(n)) return '—';
    return Number(n).toLocaleString();
}
function fmtCost(n) {
    if (!n) return '$0.00';
    return '$' + Number(n).toFixed(n >= 0.01 ? 4 : 6);
}
function fmtMs(n) {
    if (!n || isNaN(n)) return '—';
    if (n >= 1000) return (n / 1000).toFixed(1) + 's';
    return Math.round(n) + 'ms';
}

// Map prompt_id → translated display name (mirrors prompts.js
// PROMPT_NAME_BY_ID). Adding a new prompt? Update both places.
const PROMPT_NAME_BY_ID = {
    generate_candidates: 'prompts.name_generate_candidates',
    draft_resource: 'prompts.name_draft_resource',
    diagnose_failure: 'prompts.name_diagnose_failure',
    optimizer_summary: 'prompts.name_optimizer_summary',
    mine_label_query: 'prompts.name_mine_label_query',
};
function tBackendStringForPromptId(id) {
    const k = PROMPT_NAME_BY_ID[id];
    if (k && window.i18n) {
        const v = window.i18n.t(k);
        if (v && v !== k) return v;
    }
    return id || '(unknown)';
}

async function loadUsage() {
    const days = parseInt($('#prompt-usage-window').val()) || 7;
    try {
        const _r = await fetch(`/api/llm/usage/summary?days=${days}`);
        if (!_r.ok) throw new Error(`${_r.status} usage summary failed`);
        const data = await _r.json();
        lastUsage = data;
        renderUsage(data);
    } catch (e) {
        console.error('usage fetch failed', e);
    }
}

function renderUsage(data) {
    const totals = data.totals || {};
    $('#usage-total-calls').text(fmtNum(totals.calls));
    $('#usage-total-tokens').text(fmtNum(totals.total_tokens));
    $('#usage-tokens-split').text(
        `${fmtNum(totals.prompt_tokens)} in · ${fmtNum(totals.completion_tokens)} out`
    );
    $('#usage-total-cost').text(fmtCost(totals.cost_usd));
    // Avg latency = sum(latency) / sum(calls) — we don't have it directly,
    // approximate from per-prompt averages weighted by calls.
    const byPrompt = data.by_prompt || {};
    let totalCallsForLat = 0, weightedLat = 0;
    Object.values(byPrompt).forEach(p => {
        if (p.calls && p.avg_latency_ms) {
            totalCallsForLat += p.calls;
            weightedLat += p.avg_latency_ms * p.calls;
        }
    });
    $('#usage-avg-latency').text(totalCallsForLat ? fmtMs(weightedLat / totalCallsForLat) : '—');

    // Per-prompt breakdown table, sorted by total tokens desc.
    const rows = Object.entries(byPrompt)
        .map(([id, v]) => ({ id, ...v }))
        .sort((a, b) => b.total_tokens - a.total_tokens);
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    if (!rows.length) {
        $('#prompt-usage-tbody').html(
            `<tr><td colspan="6" class="form-kq-hint" style="text-align:center;padding:24px;">${escHtml(t('prompts.usage_empty'))}</td></tr>`
        );
    } else {
        $('#prompt-usage-tbody').html(rows.map(r => {
            const name = tBackendStringForPromptId(r.id);
            return `<tr>
                <td>
                    <div class="prompt-usage-row-name">${escHtml(name)}</div>
                    <code class="prompt-usage-row-id">${escHtml(r.id || '(unknown)')}</code>
                </td>
                <td>${fmtNum(r.calls)}</td>
                <td>${fmtNum(r.prompt_tokens)}</td>
                <td>${fmtNum(r.completion_tokens)}</td>
                <td>${fmtCost(r.cost_usd)}</td>
                <td>${fmtMs(r.avg_latency_ms)}</td>
            </tr>`;
        }).join(''));
    }

    renderUsageChart(data);
}

function renderUsageChart(data) {
    const el = document.getElementById('prompt-usage-chart');
    if (!el || typeof echarts === 'undefined') return;
    if (!usageChart) {
        usageChart = echarts.init(el);
        window.addEventListener('resize', () => usageChart && usageChart.resize());
    }
    const dates = (data.by_day || []).map(d => (d.date || '').slice(0, 10));
    const series = [
        {
            name: window.i18n ? window.i18n.t('prompts.usage_series_input') : 'Input tokens',
            type: 'bar',
            stack: 'tokens',
            data: (data.by_day || []).map(d => d.prompt_tokens || 0),
            itemStyle: { color: '#5c6bc0' },
        },
        {
            name: window.i18n ? window.i18n.t('prompts.usage_series_output') : 'Output tokens',
            type: 'bar',
            stack: 'tokens',
            data: (data.by_day || []).map(d => d.completion_tokens || 0),
            itemStyle: { color: '#ffa726' },
        },
        {
            name: window.i18n ? window.i18n.t('prompts.usage_series_calls') : 'Calls',
            type: 'line',
            yAxisIndex: 1,
            smooth: true,
            data: (data.by_day || []).map(d => d.calls || 0),
            itemStyle: { color: '#66bb6a' },
            lineStyle: { width: 2 },
        },
    ];
    usageChart.setOption({
        grid: { left: 56, right: 60, top: 36, bottom: 32 },
        legend: { textStyle: { color: '#a0a0b8' }, top: 4 },
        tooltip: { trigger: 'axis' },
        xAxis: {
            type: 'category',
            data: dates,
            axisLabel: { color: '#a0a0b8', fontSize: 10 },
            axisLine: { lineStyle: { color: '#3a3a5c' } },
        },
        yAxis: [
            {
                type: 'value',
                name: 'tokens',
                nameTextStyle: { color: '#a0a0b8', fontSize: 10 },
                axisLabel: { color: '#a0a0b8', fontSize: 10 },
                splitLine: { lineStyle: { color: 'rgba(160,160,184,0.1)' } },
            },
            {
                type: 'value',
                name: 'calls',
                nameTextStyle: { color: '#a0a0b8', fontSize: 10 },
                axisLabel: { color: '#a0a0b8', fontSize: 10 },
                splitLine: { show: false },
            },
        ],
        series,
    }, true);
}

$(function () {
    loadUsage();
    $('#prompt-usage-window').on('change', loadUsage);
    $('#prompt-usage-refresh').on('click', loadUsage);
    document.addEventListener('oxysourcing:lang-change', () => {
        if (lastUsage) renderUsage(lastUsage);
    });
});
