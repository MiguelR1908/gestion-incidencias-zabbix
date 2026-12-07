/* Solo se inyecta en HTML sintético de auditoría, nunca en la aplicación. */
document.addEventListener('DOMContentLoaded', () => setTimeout(() => {
    const visibles = [...document.querySelectorAll('body *')].filter(e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden' && !e.closest('.visually-hidden,.sr-only,[aria-hidden="true"]'));
    const tables = [...document.querySelectorAll('table')].filter(e => e.getClientRects().length);
    const pruebasColumnas = [...document.querySelectorAll('.ui-column-options')].map(options => {
        const checkbox = options.querySelector('input:not(:disabled)');
        if (!checkbox) return true;
        const table = options.nextElementSibling;
        const column = Number(checkbox.id.split('-').at(-1));
        const initial = checkbox.checked;
        checkbox.checked = !initial;
        checkbox.dispatchEvent(new Event('change'));
        const ok = table.tHead.rows[0].cells[column].hidden === initial;
        checkbox.checked = initial;
        checkbox.dispatchEvent(new Event('change'));
        return ok;
    });
    const resultado = {
        ancho: innerWidth, alto: innerHeight, anchoDocumento: document.documentElement.scrollWidth,
        desbordes: visibles.filter(e => e.getBoundingClientRect().right > innerWidth + 2 && getComputedStyle(e).position !== 'fixed').slice(0,15).map(e => ({etiqueta: e.tagName, clase: e.className})),
        tablas: tables.map(e => ({clase: e.className, ancho: Math.round(e.getBoundingClientRect().width), contenedor: e.parentElement.clientWidth})),
        textosPequenos: visibles.filter(e => [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()) && parseFloat(getComputedStyle(e).fontSize) < 12).length,
        detalleTextosPequenos: visibles.filter(e => [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()) && parseFloat(getComputedStyle(e).fontSize) < 12).slice(0,40).map(e => ({clase: e.className, etiqueta: e.tagName, texto: e.textContent.trim().slice(0,60), tamano: getComputedStyle(e).fontSize})),
        accionesOcultas: [...document.querySelectorAll('td[hidden]')].filter(td => td.querySelector('a.btn,button,form')).length,
        selectorColumnasCorrecto: pruebasColumnas.every(Boolean),
    };
    const salida = document.createElement('script'); salida.id = 'metricas-ui'; salida.type = 'application/json';
    salida.textContent = JSON.stringify(resultado); document.body.append(salida);
}, 300));
