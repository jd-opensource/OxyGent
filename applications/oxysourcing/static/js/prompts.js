let allPrompts = [];
let currentPromptId = null;
let currentPrompt = null;
let viewingVersion = null;

// Backend-supplied strings (prompts.py) we translate client-side without
// modifying the API. The `audit.subject.*` translation table for the
// audit page lives in audit.js; here we cover all 5 default prompts'
// names + descriptions plus the auto-generated version notes.
const PROMPT_STRING_KEYS = {
    // Names
    'Generate Candidates': 'prompts.name_generate_candidates',
    'Draft Resource (AI)': 'prompts.name_draft_resource',
    'Diagnose Eval Failure (AI)': 'prompts.name_diagnose_failure',
    'Optimizer Summary (AI)': 'prompts.name_optimizer_summary',
    'Mine: Label Query Cluster (AI)': 'prompts.name_mine_label_query',
    // Descriptions
    'Generate candidate descriptors/queries for a resource':
        'prompts.desc_generate_candidates',
    'From a one-line user idea, draft a complete Resource (name, content, notes, descriptors, candidates, test_queries, tags, custom fields).':
        'prompts.desc_draft_resource',
    'Read a failing eval case and produce a structured diagnosis + concrete patches the user can one-click apply.':
        'prompts.desc_diagnose_failure',
    'Summarize the outcome of the autonomous optimizer run for the user.':
        'prompts.desc_optimizer_summary',
    'Given a production query cluster + its top-K historical hits, decide which resource it should route to (or whether it represents an uncovered new intent).':
        'prompts.desc_mine_label_query',
    // Version notes
    'Initial': 'prompts.note_initial',
};
function tBackendString(s) {
    if (!s) return s;
    const k = PROMPT_STRING_KEYS[s];
    if (k && window.i18n) return window.i18n.t(k);
    // "Rollback to v3" → translate via {ver}
    const m = /^Rollback to v(\d+)$/.exec(s);
    if (m && window.i18n) return window.i18n.tf('prompts.note_rollback', { ver: m[1] });
    // "Version 4" auto-note
    const m2 = /^Version (\d+)$/.exec(s);
    if (m2 && window.i18n) return window.i18n.tf('prompts.note_version_n', { n: m2[1] });
    return s;
}

// Where each prompt is invoked in the system. Helps the user find what
// they'd be editing before they start tweaking. The frontend is the only
// place this association is documented — backend just renders templates.
const PROMPT_USAGE_KEYS = {
    generate_candidates: 'prompts.usage.generate_candidates',
    draft_resource: 'prompts.usage.draft_resource',
    diagnose_failure: 'prompts.usage.diagnose_failure',
    optimizer_summary: 'prompts.usage.optimizer_summary',
    mine_label_query: 'prompts.usage.mine_label_query',
};

// Extract {{name}} and {{#name}}…{{/name}} identifiers from a template
// so we can render an accurate, per-prompt variable hint instead of the
// hardcoded one we used to ship.
function extractPlaceholders(text) {
    const vars = new Set();
    const conds = new Set();
    if (!text) return { vars: [], conds: [] };
    const re = /\{\{(#?)(\w+)\}\}/g;
    let m;
    while ((m = re.exec(text))) {
        if (m[1] === '#') conds.add(m[2]);
        else if (m[2]) vars.add(m[2]);
    }
    // A name appearing only as {{#x}}/{{/x}} but never as {{x}} is still
    // a runtime variable — show it under "vars" for clarity.
    conds.forEach(c => vars.add(c));
    return { vars: [...vars], conds: [...conds] };
}

function renderParamsHint(prompt) {
    const $hint = $('#prompt-params');
    if (!prompt) { $hint.empty(); return; }
    const sys = prompt.versions.find(v => v.version === viewingVersion);
    const tpl = (sys ? sys.user_prompt : prompt.user_prompt) +
                '\n' + (sys ? sys.system_prompt : prompt.system_prompt);
    const { vars, conds } = extractPlaceholders(tpl);
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    const usageKey = PROMPT_USAGE_KEYS[prompt.id];
    const usageText = usageKey && window.i18n ? window.i18n.t(usageKey) : '';
    const usageHtml = (usageText && usageText !== usageKey)
        ? `<div class="prompt-usage"><span class="prompt-usage-label">${escHtml(t('prompts.used_in'))}</span> ${escHtml(usageText)}</div>`
        : '';
    const varsHtml = vars.length
        ? `<div><span class="prompt-vars-label">${escHtml(t('prompts.vars_intro'))}</span> ${
            vars.map(v => `<code>{{${escHtml(v)}}}</code>`).join(' ')
          } <span class="form-kq-hint">${escHtml(t('prompts.vars_intro_tail'))}</span></div>`
        : '';
    const condsHtml = conds.length
        ? `<div style="margin-top:4px;"><span class="prompt-vars-label">${escHtml(t('prompts.cond_block_intro'))}</span> ${
            conds.map(c => `<code>{{#${escHtml(c)}}}…{{/${escHtml(c)}}}</code>`).join(' ')
          } <span class="form-kq-hint">${escHtml(t('prompts.cond_block_tail_short'))}</span></div>`
        : '';
    $hint.html(usageHtml + varsHtml + condsHtml);
}

function renderPromptList() {
    const $list = $('#prompt-list');
    $list.html(allPrompts.map(p => {
        const isActive = p.id === currentPromptId;
        return `<div class="prompt-list-item ${isActive ? 'active' : ''}" data-id="${escHtml(p.id)}">
            <div class="prompt-list-name">${escHtml(tBackendString(p.name))}</div>
            <div class="prompt-list-desc">${escHtml(tBackendString(p.description))}</div>
            <div class="prompt-list-meta">
                <code class="prompt-list-id">${escHtml(p.id)}</code>
                <span class="prompt-list-version">v${p.current_version}</span>
            </div>
        </div>`;
    }).join(''));
}

async function loadPromptList() {
    try {
        const r1 = await fetch('/api/prompts');
        if (!r1.ok) throw new Error(`${r1.status} list prompts failed`);
        allPrompts = await r1.json();
        if (!allPrompts.length) return;
        renderPromptList();
        const target = allPrompts.find(p => p.id === currentPromptId) || allPrompts[0];
        await selectPrompt(target.id);
    } catch (e) {
        console.error(e);
    }
}

async function selectPrompt(id) {
    currentPromptId = id;
    renderPromptList();
    try {
        const _r = await fetch(`/api/prompts/${id}`);
        if (!_r.ok) throw new Error(`${_r.status} load prompt failed`);
        const p = await _r.json();
        currentPrompt = p;
        viewingVersion = p.current_version;
        $('#prompt-name').text(tBackendString(p.name));
        $('#prompt-desc').text(tBackendString(p.description));
        $('#prompt-version').text(p.current_version);
        $('#prompt-current-version-label').text(`v${p.current_version}`);
        $('#prompt-system').val(p.system_prompt);
        $('#prompt-user').val(p.user_prompt);
        $('#prompt-temp').val(p.temperature);
        $('#temp-value').text(p.temperature);
        $('#prompt-note').val('');
        renderVersions(p.versions);
        renderParamsHint(p);
    } catch (e) {
        console.error(e);
    }
}

function renderVersions(versions) {
    const $list = $('#prompt-versions');
    const sorted = [...versions].sort((a, b) => b.version - a.version);
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : (k) => k;
    $list.html(sorted.map(v => {
        const isCurrent = v.version === currentPrompt.current_version;
        const isViewing = v.version === viewingVersion;
        const classes = ['prompt-version-item'];
        if (isCurrent) classes.push('active');
        if (isViewing && !isCurrent) classes.push('viewing');
        return `
        <div class="${classes.join(' ')}" data-version="${v.version}">
            <div class="prompt-version-row">
                <span class="prompt-version-num">v${v.version}${isCurrent ? ` <span class="prompt-version-current-tag">${escHtml(t('prompts.tag_current'))}</span>` : ''}${isViewing && !isCurrent ? ` <span class="prompt-version-viewing-tag">${escHtml(t('prompts.tag_viewing'))}</span>` : ''}</span>
                <span class="prompt-version-date">${new Date(v.created_at).toLocaleString()}</span>
            </div>
            ${v.note ? `<div class="prompt-version-note">${escHtml(tBackendString(v.note))}</div>` : ''}
            <div class="prompt-version-actions">
                <button class="btn btn-sm btn-version-view" data-version="${v.version}" title="${escHtml(t('prompts.btn_view_title'))}">${escHtml(t('prompts.btn_view'))}</button>
                <button class="btn btn-sm btn-version-rollback" data-version="${v.version}" ${isCurrent ? 'disabled' : ''} title="${escHtml(t('prompts.btn_rollback_title'))}">${escHtml(t('prompts.btn_rollback'))}</button>
            </div>
        </div>`;
    }).join(''));
}

$(function () {
    loadPromptList();

    $('#prompt-list').on('click', '.prompt-list-item', function () {
        const id = $(this).data('id');
        if (id && id !== currentPromptId) selectPrompt(id);
    });

    $('#prompt-temp').on('input', function () {
        $('#temp-value').text($(this).val());
    });

    $('#btn-save-prompt').on('click', async function () {
        if (!currentPromptId) return;
        const $btn = $(this);
        // Disable + show "Saving…" so the busy state is obvious — the
        // earlier disable-only flicker looked like the button was broken.
        const orig = $btn.text();
        $btn.prop('disabled', true).text(window.i18n ? window.i18n.t('generic.saving') || orig : orig);
        try {
            const _r = await fetch(`/api/prompts/${currentPromptId}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    system_prompt: $('#prompt-system').val(),
                    user_prompt: $('#prompt-user').val(),
                    temperature: parseFloat($('#prompt-temp').val()),
                    note: $('#prompt-note').val().trim(),
                }),
            });
            if (!_r.ok) {
                const err = await _r.json().catch(() => ({}));
                throw new Error(err.detail || `${_r.status} save failed`);
            }
            const resp = await _r.json();
            currentPrompt = resp;
            viewingVersion = resp.current_version;
            // Refresh the sidebar list since current_version + name might
            // be cached in `allPrompts`.
            const idx = allPrompts.findIndex(p => p.id === resp.id);
            if (idx >= 0) {
                allPrompts[idx] = {
                    id: resp.id, name: resp.name, description: resp.description,
                    current_version: resp.current_version,
                };
                renderPromptList();
            }
            $('#prompt-version').text(resp.current_version);
            $('#prompt-current-version-label').text(`v${resp.current_version}`);
            $('#prompt-note').val('');
            renderVersions(resp.versions);
            renderParamsHint(resp);
        } catch (e) {
            showToast(i18n.tf('prompts.save_failed', {err: e.message || e}), 'error');
        } finally {
            $btn.prop('disabled', false).text(orig);
        }
    });

    $('#prompt-versions').on('click', '.btn-version-view', function (e) {
        e.stopPropagation();
        const ver = $(this).data('version');
        const v = currentPrompt.versions.find(x => x.version === ver);
        if (!v) return;
        viewingVersion = ver;
        $('#prompt-system').val(v.system_prompt);
        $('#prompt-user').val(v.user_prompt);
        $('#prompt-temp').val(v.temperature);
        $('#temp-value').text(v.temperature);
        renderVersions(currentPrompt.versions);
        renderParamsHint(currentPrompt);
    });

    $('#prompt-versions').on('click', '.btn-version-rollback', async function (e) {
        e.stopPropagation();
        const ver = $(this).data('version');
        if (!await showConfirm(i18n.tf('prompts.confirm_rollback', {ver}))) return;
        try {
            const _r = await fetch(`/api/prompts/${currentPromptId}/rollback`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ version: ver }),
            });
            if (!_r.ok) {
                const err = await _r.json().catch(() => ({}));
                throw new Error(err.detail || `${_r.status} rollback failed`);
            }
            const resp = await _r.json();
            currentPrompt = resp;
            viewingVersion = resp.current_version;
            $('#prompt-system').val(resp.system_prompt);
            $('#prompt-user').val(resp.user_prompt);
            $('#prompt-temp').val(resp.temperature);
            $('#temp-value').text(resp.temperature);
            $('#prompt-version').text(resp.current_version);
            $('#prompt-current-version-label').text(`v${resp.current_version}`);
            const idx = allPrompts.findIndex(p => p.id === resp.id);
            if (idx >= 0) {
                allPrompts[idx].current_version = resp.current_version;
                renderPromptList();
            }
            renderVersions(resp.versions);
            renderParamsHint(resp);
        } catch (e) {
            showToast(i18n.tf('prompts.rollback_failed', {err: e.message || e}), 'error');
        }
    });

    document.addEventListener('oxysourcing:lang-change', function () {
        renderPromptList();
        if (currentPrompt) {
            $('#prompt-name').text(tBackendString(currentPrompt.name));
            $('#prompt-desc').text(tBackendString(currentPrompt.description));
            renderVersions(currentPrompt.versions);
            renderParamsHint(currentPrompt);
        }
    });

    // ===== Replay =====
    $('#btn-replay-prompt').on('click', function () {
        if (!currentPromptId) return;
        $('#replay-results').empty();
        $('#replay-status').text(window.i18n ? window.i18n.t('prompts.replay_hint') : '');
        $('#replay-modal').addClass('active');
    });
    $('#replay-close').on('click', () => $('#replay-modal').removeClass('active'));
    $('#replay-run').on('click', runReplay);
});

// ===== Replay =====
async function runReplay() {
    if (!currentPromptId) return;
    const $btn = $('#replay-run');
    const $status = $('#replay-status');
    const sample_size = parseInt($('#replay-sample-size').val()) || 5;
    const since_days = parseInt($('#replay-since-days').val()) || 30;
    $btn.prop('disabled', true);
    $status.text(window.i18n ? window.i18n.t('prompts.replay_running') : 'Running…');
    try {
        const _r = await fetch(`/api/prompts/${currentPromptId}/replay`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                system_prompt: $('#prompt-system').val(),
                user_prompt: $('#prompt-user').val(),
                temperature: parseFloat($('#prompt-temp').val()),
                sample_size,
                since_days,
            }),
        });
        if (!_r.ok) {
            const err = await _r.json().catch(() => ({}));
            throw new Error(err.detail || `${_r.status} replay failed`);
        }
        const resp = await _r.json();
        renderReplayResults(resp);
    } catch (e) {
        $status.text((window.i18n ? window.i18n.t('prompts.replay_failed') : 'Replay failed') + ': ' + (e.message || e));
    } finally {
        $btn.prop('disabled', false);
    }
}

function fmtNum(n) {
    if (n == null || isNaN(n)) return '—';
    return Number(n).toLocaleString();
}
function fmtMs(n) {
    if (!n || isNaN(n)) return '—';
    if (n >= 1000) return (n / 1000).toFixed(1) + 's';
    return Math.round(n) + 'ms';
}

function renderReplayResults(resp) {
    const $r = $('#replay-results');
    const t = window.i18n ? window.i18n.t.bind(window.i18n) : k => k;
    if (!resp.samples || !resp.samples.length) {
        $('#replay-status').text(
            resp.message === 'no_history'
                ? t('prompts.replay_no_history')
                : t('prompts.replay_no_samples')
        );
        $r.empty();
        return;
    }
    $('#replay-status').text(window.i18n
        ? window.i18n.tf('prompts.replay_summary', { n: resp.samples.length })
        : `Ran ${resp.samples.length} samples`);
    $r.html(resp.samples.map((s, i) => `
        <div class="replay-sample">
            <div class="replay-sample-head">
                <span class="replay-sample-num">#${i + 1}</span>
                <span class="replay-sample-ts">${fmtTime(s.ts)}</span>
                <span class="replay-sample-meta">
                    ${escHtml(t('prompts.replay_input_tokens'))} ${fmtNum(s.old_total_tokens)} ·
                    ${fmtMs(s.old_latency_ms)}
                </span>
            </div>
            <details class="replay-sample-input">
                <summary>${escHtml(t('prompts.replay_show_input'))}</summary>
                <pre class="replay-pre replay-pre-input">${escHtml(s.user_prompt || '')}</pre>
            </details>
            <div class="replay-diff">
                <div class="replay-col replay-col-old">
                    <div class="replay-col-head">${escHtml(t('prompts.replay_old'))} <span class="replay-col-temp">T=${s.old_temperature}</span></div>
                    <pre class="replay-pre">${escHtml(s.old_output || '')}</pre>
                </div>
                <div class="replay-col replay-col-new">
                    <div class="replay-col-head">${escHtml(t('prompts.replay_new'))} <span class="replay-col-temp">T=${s.new_temperature}</span></div>
                    <pre class="replay-pre">${escHtml(s.new_output || '')}</pre>
                </div>
            </div>
        </div>
    `).join(''));
}

function fmtTime(iso) {
    if (!iso) return '';
    try { return new Date(iso).toLocaleString(); } catch (e) { return iso; }
}
