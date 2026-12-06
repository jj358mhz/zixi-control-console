// Source, channel and target pages: dry-run flag, confirm modal, filter,
// status chips, selection, the batch bar and Assign to channel.
(function () {
    // ---- Confirm modal (promise-based) ----
    function askConfirm(title, body, okClass) {
        const modal = document.getElementById('confirm-modal');
        if (!modal) return Promise.resolve(window.confirm(body));
        const ok = document.getElementById('confirm-ok');
        const cancel = document.getElementById('confirm-cancel');
        document.getElementById('confirm-title').textContent = title;
        document.getElementById('confirm-body').textContent = body;
        ok.className = 'button button--primary' + (okClass ? ' ' + okClass : '');
        modal.hidden = false;
        ok.focus();
        return new Promise(resolve => {
            function done(answer) {
                modal.hidden = true;
                ok.removeEventListener('click', yes);
                cancel.removeEventListener('click', no);
                document.removeEventListener('keydown', key);
                resolve(answer);
            }
            const yes = () => done(true);
            const no = () => done(false);
            const key = e => { if (e.key === 'Escape') done(false); };
            ok.addEventListener('click', yes);
            cancel.addEventListener('click', no);
            document.addEventListener('keydown', key);
        });
    }

    const isDryRun = () => document.getElementById('global-dry-run')?.checked;

    // Row buttons with data-confirm ask first (not in dry-run, where nothing
    // reaches ZEN Master). Batch runs pass confirmed=true to skip this.
    document.addEventListener('htmx:confirm', function (e) {
        const el = e.detail.elt;
        const question = el.dataset && el.dataset.confirm;
        if (!question || isDryRun() || el.dataset.confirmed === '1') return;
        e.preventDefault();
        askConfirm('Confirm', question, 'button--confirm--' + el.dataset.action).then(ok => {
            if (ok) e.detail.issueRequest(true);
        });
    });

    // ---- Timed mute ----
    // UTC times the server renders, shown in the viewer's own time zone.
    function localizeTimes() {
        document.querySelectorAll('time[data-local-time]').forEach(el => {
            const d = new Date(el.dateTime);
            if (isNaN(d)) return;
            const sameDay = d.toDateString() === new Date().toDateString();
            el.textContent = d.toLocaleString([], sameDay
                ? {hour: 'numeric', minute: '2-digit'}
                : {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'});
            el.title = d.toLocaleString([], {dateStyle: 'full', timeStyle: 'long'});
        });
    }
    document.addEventListener('htmx:afterSettle', localizeTimes);
    document.addEventListener('htmx:oobAfterSwap', localizeTimes);

    // The panel is position: fixed (its table clips overflow), so place it
    // under its button on open, right edges lined up, and flip it above the
    // button when there's no room below. Scrolling closes it.
    document.addEventListener('toggle', e => {
        const menu = e.target;
        if (!menu.matches || !menu.matches('.mute-menu') || !menu.open) return;
        const btn = menu.querySelector('summary').getBoundingClientRect();
        const panel = menu.querySelector('.mute-menu__panel');
        const h = panel.offsetHeight;
        const below = btn.bottom + 4 + h <= window.innerHeight;
        panel.style.top = (below ? btn.bottom + 4 : Math.max(4, btn.top - 4 - h)) + 'px';
        panel.style.left = Math.max(4, btn.right - panel.offsetWidth) + 'px';
    }, true);
    window.addEventListener('scroll', () => {
        document.querySelectorAll('.mute-menu[open]').forEach(m => { m.open = false; });
    }, {passive: true});

    // A pick in the mute menu closes it.
    document.addEventListener('click', e => {
        if (e.target.closest('.mute-menu__item')) e.target.closest('details').open = false;
        document.querySelectorAll('.mute-menu[open]').forEach(menu => {
            if (!menu.contains(e.target)) menu.open = false;
        });
    });

    // "Mute until": the browser knows the viewer's time zone, so it sends UTC.
    document.addEventListener('click', e => {
        const btn = e.target.closest('[data-mute-until]');
        if (!btn) return;
        const input = btn.closest('.mute-menu__custom').querySelector('.mute-menu__until');
        const when = input.value ? new Date(input.value) : null;
        if (!when || isNaN(when)) { input.focus(); return; }
        btn.closest('details').open = false;
        htmx.ajax('POST', `/objects/${btn.dataset.muteUntil}/action`, {
            values: {action: 'mute', until: when.toISOString(), dry_run: isDryRun() ? '1' : '0'},
            swap: 'none',
            source: btn.closest('.obj-row') || btn,
        });
    });

    document.addEventListener('DOMContentLoaded', function () {
        localizeTimes();

        // ---- Dry-run ----
        const dryRunCb = document.getElementById('global-dry-run');
        const dryRunValue = document.getElementById('global-dry-run-value');
        if (dryRunCb) {
            const sync = () => {
                const v = dryRunCb.checked ? '1' : '0';
                if (dryRunValue) dryRunValue.value = v;
                document.querySelectorAll('.dry-run-flag').forEach(el => { el.value = v; });
                document.body.classList.toggle('dry-run', dryRunCb.checked);
            };
            dryRunCb.addEventListener('change', sync);
            sync();
        }

        const batchBar = document.getElementById('batch-bar');
        if (!batchBar) return;  // detail page: no list controls

        const batchCount = document.getElementById('batch-count');
        const sectionCbs = document.querySelectorAll('.section-selectall__cb');
        const rows = () => document.querySelectorAll('.obj-row');
        const selected = () => Array.from(document.querySelectorAll('.obj-checkbox:checked'))
            .map(cb => cb.closest('.obj-row'));

        function updateBatchBar() {
            const n = selected().length;
            batchBar.hidden = n === 0;
            batchCount.textContent = n;
            sectionCbs.forEach(sc => {
                const sec = document.getElementById('section-' + sc.dataset.section);
                const boxes = sec.querySelectorAll('.obj-row:not([hidden]) .obj-checkbox');
                const on = sec.querySelectorAll('.obj-row:not([hidden]) .obj-checkbox:checked');
                sc.checked = boxes.length > 0 && on.length === boxes.length;
                sc.indeterminate = on.length > 0 && on.length < boxes.length;
            });
        }

        document.addEventListener('change', e => {
            if (e.target.matches('.obj-checkbox')) updateBatchBar();
        });
        sectionCbs.forEach(sc => sc.addEventListener('change', () => {
            const sec = document.getElementById('section-' + sc.dataset.section);
            sec.querySelectorAll('.obj-row:not([hidden]) .obj-checkbox').forEach(cb => { cb.checked = sc.checked; });
            updateBatchBar();
        }));
        document.getElementById('batch-clear').addEventListener('click', () => {
            document.querySelectorAll('.obj-checkbox:checked').forEach(cb => { cb.checked = false; });
            updateBatchBar();
        });

        // ---- Filter text + status chips ----
        const filter = document.getElementById('obj-filter');
        let statusFilter = new URLSearchParams(location.search).get('status') || '';
        const chips = document.querySelectorAll('[data-status-filter]');

        function applyFilter() {
            const q = (filter?.value || '').trim().toLowerCase();
            document.querySelectorAll('.account-section').forEach(sec => {
                let shown = 0;
                sec.querySelectorAll('.obj-row').forEach(row => {
                    const match = (!q || row.dataset.search.includes(q))
                        && (!statusFilter || row.dataset.status === statusFilter);
                    row.hidden = !match;
                    if (match) shown++;
                    else row.querySelector('.obj-checkbox').checked = false;
                });
                const count = sec.querySelector('[data-section-count]');
                if (count) count.textContent = shown;
                const anyRows = sec.querySelector('.obj-row');
                sec.hidden = !!anyRows && shown === 0 && (q || statusFilter);
            });
            document.querySelectorAll('.workspace-nav__chip').forEach(chip => {
                const t = document.getElementById(chip.dataset.target);
                chip.hidden = !!t && t.hidden;
            });
            chips.forEach(c => c.classList.toggle('status-chip--active', c.dataset.statusFilter === statusFilter));
            updateBatchBar();
        }
        if (filter) filter.addEventListener('input', applyFilter);
        chips.forEach(c => c.addEventListener('click', () => {
            statusFilter = c.dataset.statusFilter;
            const url = new URL(location.href);
            if (statusFilter) url.searchParams.set('status', statusFilter);
            else url.searchParams.delete('status');
            history.replaceState(null, '', url);
            applyFilter();
        }));
        // A poll can change a row's status; keep the filter honest.
        document.body.addEventListener('htmx:oobAfterSwap', e => {
            const row = e.detail.target?.closest?.('.obj-row');
            if (!row) return;
            const pill = row.querySelector('.badge--status');
            const m = pill && pill.className.match(/badge--status--(\w+)/);
            if (m) row.dataset.status = m[1];
        });
        if ((filter && filter.value) || statusFilter) applyFilter();

        window.initWorkspaceSections?.();
        window.initShiftSelect?.();

        // ---- Batch actions ----
        // One request per row, a few at a time; each answer swaps that row's cells.
        async function runBatch(targets, makeRequest) {
            const queue = targets.slice();
            const workers = Array.from({length: Math.min(4, queue.length)}, async () => {
                while (queue.length) {
                    const row = queue.shift();
                    try { await makeRequest(row); } catch (_) { /* row shows its own error */ }
                }
            });
            await Promise.all(workers);
        }

        batchBar.querySelectorAll('[data-batch-action]').forEach(btn => btn.addEventListener('click', async () => {
            const action = btn.dataset.batchAction;
            const targets = selected();
            if (!targets.length) return;
            if (btn.dataset.batchConfirm && !isDryRun()) {
                const names = targets.slice(0, 8).map(r => r.dataset.name).join(', ');
                const more = targets.length > 8 ? ` and ${targets.length - 8} more` : '';
                const ok = await askConfirm(
                    `${btn.textContent.trim()} ${targets.length} object${targets.length === 1 ? '' : 's'}?`,
                    `${names}${more}`, 'button--confirm--' + action);
                if (!ok) return;
            }
            const values = {action, dry_run: isDryRun() ? '1' : '0'};
            const muteFor = document.getElementById('batch-mute-for');
            if (action === 'mute' && muteFor && muteFor.value) values.minutes = muteFor.value;
            btn.disabled = true;
            await runBatch(targets, row => htmx.ajax('POST', `/objects/${row.dataset.id}/action`, {
                values,
                swap: 'none',
                source: row,
            }));
            btn.disabled = false;
        }));

        batchBar.querySelector('[data-batch-refresh]')?.addEventListener('click', async e => {
            e.target.disabled = true;
            await runBatch(selected(), row => htmx.ajax('POST', `/objects/${row.dataset.id}/refresh`, {
                swap: 'none', source: row,
            }));
            e.target.disabled = false;
        });

        // ---- Assign to channel (targets page) ----
        const assignBtn = document.getElementById('batch-assign');
        const assignModal = document.getElementById('assign-modal');
        if (assignBtn && assignModal) {
            const select = document.getElementById('assign-channel');
            assignBtn.addEventListener('click', () => {
                const picked = selected();
                const ok = picked.filter(r => r.dataset.assignable === '1');
                const accounts = new Set(ok.map(r => r.dataset.account));
                const body = document.getElementById('assign-body');
                const skipped = picked.length - ok.length;
                if (!ok.length) {
                    askConfirm('Nothing to assign',
                        'Only RIST, RTMP, SRT, UDP/RTP, Zixi Pull and Zixi Push targets can be assigned to a pass-through channel.');
                    return;
                }
                if (accounts.size > 1) {
                    askConfirm('Pick one account', 'Select targets from a single ZEN account to assign them together.');
                    return;
                }
                const account = [...accounts][0];
                let first = null;
                Array.from(select.options).forEach(opt => {
                    opt.hidden = opt.dataset.account !== account;
                    opt.disabled = opt.hidden;
                    if (!opt.hidden && !first) first = opt;
                });
                if (!first) {
                    askConfirm('No channels', 'This account has no pass-through channels.');
                    return;
                }
                select.value = first.value;
                body.textContent = `${ok.length} target${ok.length === 1 ? '' : 's'}` +
                    (skipped ? ` (${skipped} skipped: their type can't be assigned)` : '') +
                    (isDryRun() ? ' — dry run' : '');
                const ids = document.getElementById('assign-ids');
                ids.replaceChildren(...ok.map(r => Object.assign(document.createElement('input'),
                    {type: 'hidden', name: 'target_ids', value: r.dataset.id})));
                assignModal.hidden = false;
                select.focus();
            });
            assignModal.querySelector('[data-modal-cancel]').addEventListener('click', () => { assignModal.hidden = true; });
        }
    });
    // Copy a block's text (the raw JSON) to the clipboard.
    document.addEventListener('click', e => {
        const btn = e.target.closest && e.target.closest('[data-copy]');
        if (!btn) return;
        const el = document.querySelector(btn.dataset.copy);
        if (!el || !navigator.clipboard) return;
        navigator.clipboard.writeText(el.textContent).then(() => {
            const label = btn.textContent;
            btn.textContent = 'Copied';
            setTimeout(() => { btn.textContent = label; }, 1500);
        });
    });
    // Play in VLC / Copy link: ask the console for the source's signed
    // zixi:// link (read live, audited), then open or copy it.
    document.addEventListener('click', async e => {
        const btn = e.target.closest && e.target.closest('[data-play]');
        if (!btn) return;
        const box = btn.closest('.play');
        const status = box.querySelector('.play__status');
        const body = new URLSearchParams();
        if (box.querySelector('[data-play-private]').checked) body.set('private', '1');
        const csrf = JSON.parse(document.body.getAttribute('hx-headers') || '{}')['X-CSRFToken'];
        status.textContent = 'Asking ZEN Master…';
        btn.disabled = true;
        try {
            const resp = await fetch(box.dataset.playUrl, {
                method: 'POST', body, headers: {'X-CSRFToken': csrf || ''}, credentials: 'same-origin',
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data.url) throw new Error(data.error || 'No play link.');
            if (btn.dataset.play === 'copy') {
                await navigator.clipboard.writeText(data.url);
                status.textContent = 'Copied. Paste it into VLC (Open Network Stream).';
            } else {
                window.location.href = data.url;
                status.textContent = 'Opening VLC…';
            }
        } catch (err) {
            status.textContent = err.message;
        } finally {
            btn.disabled = false;
        }
    });
})();
