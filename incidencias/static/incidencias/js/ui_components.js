/* Presentación progresiva. No envía formularios ni modifica datos. */
document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('table.data-table,table.report-table,table.sla-table,table.sla-config-table,table.incident-table').forEach((table,index) => {
        const headers = [...table.querySelectorAll('thead tr:first-child th')];
        const rows = [...table.tBodies].flatMap(body => [...body.rows]);
        if (!headers.length || headers.some(h => h.colSpan > 1)) return;
        table.classList.add('ui-mobile-cards');
        headers.forEach(h => { if (!h.scope) h.scope = 'col'; });
        rows.forEach(row => {
            if (row.cells.length === headers.length) [...row.cells].forEach((cell,i) => { cell.dataset.label = headers[i].textContent.trim(); });
        });
        if (headers.length <= 8) return;
        const selected = new Set([0,1]);
        const actions = new Set();
        headers.forEach((h,i) => {
            if (/acci[oó]n|acciones/i.test(h.textContent) || rows.some(row => row.cells.length === headers.length && row.cells[i].querySelector('a.btn,button,form'))) actions.add(i);
            if (/estado|severidad|nodo|cumplimiento|resoluci[oó]n|confirmaci[oó]n/i.test(h.textContent) && selected.size < 6) selected.add(i);
        });
        actions.forEach(i => selected.add(i));
        headers.forEach((_,i) => { if (selected.size < 5) selected.add(i); });
        const options = document.createElement('details'); options.className = 'ui-column-options';
        const summary = document.createElement('summary');
        const emptyRows = rows.filter(row => row.cells.length === 1 && row.cells[0].colSpan > 1);
        const update = () => {
            summary.textContent = `Columnas visibles (${selected.size} de ${headers.length}) · Mostrar más datos`;
            emptyRows.forEach(row => { row.cells[0].colSpan = selected.size; });
        }; update();
        window.addEventListener('beforeprint', () => emptyRows.forEach(row => { row.cells[0].colSpan = headers.length; }));
        window.addEventListener('afterprint', update);
        const fields = document.createElement('fieldset');
        const legend = document.createElement('legend'); legend.textContent = 'Seleccionar columnas de esta tabla'; fields.append(legend);
        const apply = (i,visible) => { headers[i].hidden = !visible; rows.forEach(row => { if (row.cells.length === headers.length) row.cells[i].hidden = !visible; }); };
        headers.forEach((h,i) => {
            const label = document.createElement('label'); const input = document.createElement('input');
            input.type = 'checkbox'; input.checked = selected.has(i); input.id = `ui-table-${index}-column-${i}`;
            if (actions.has(i)) { input.disabled = true; input.title = 'Las acciones permanecen siempre visibles'; }
            input.addEventListener('change', () => {
                if (!input.checked && selected.size === 1) { input.checked = true; return; }
                if (input.checked) selected.add(i); else selected.delete(i);
                apply(i,input.checked); update();
            });
            label.append(input,document.createTextNode(h.textContent.trim())); fields.append(label); apply(i,input.checked);
        });
        options.append(summary,fields); table.parentElement.insertBefore(options,table);
    });
});
