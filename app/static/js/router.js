// Router page: a preset differing from what's on air arms the row and its
// Take button; a take on an on-air destination asks first (the confirm
// modal in objects.js reads data-confirm).
(function () {
    function update(row) {
        const select = row.querySelector('.route-preset__select');
        const current = row.querySelector('.route-current');
        const btn = row.querySelector('.button--take');
        if (!select || !current || !btn) return;
        const armed = select.value !== current.dataset.sourceId;
        const blocked = btn.dataset.blocked === '1';
        row.classList.toggle('route-row--armed', armed && !blocked);
        btn.disabled = blocked || !armed;
        const name = select.selectedOptions[0]?.dataset.name || 'this source';
        if (btn.dataset.onAir === '1') {
            const outputs = btn.dataset.outputs ? ` Its outputs (${btn.dataset.outputs}) switch now.` : '';
            btn.dataset.confirm = `Route “${name}” to “${btn.dataset.dest}”? It's on air.${outputs}`;
        } else {
            delete btn.dataset.confirm;
        }
    }
    const updateAll = () => document.querySelectorAll('.route-row').forEach(update);

    document.addEventListener('change', e => {
        if (e.target.matches('.route-preset__select')) update(e.target.closest('.route-row'));
    });
    document.addEventListener('htmx:afterSettle', updateAll);
    document.addEventListener('htmx:oobAfterSwap', updateAll);
    document.addEventListener('DOMContentLoaded', updateAll);
})();
