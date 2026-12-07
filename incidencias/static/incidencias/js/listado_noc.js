(() => {
    const drawer = document.getElementById('noc-drawer');
    const content = document.getElementById('noc-drawer-content');
    let controller, opener;
    async function cargarPanel(url, fallbackHref) {
        controller?.abort();
        controller = new AbortController();
        content.textContent = 'Cargando incidencia…';
        try {
            const response = await fetch(url, {signal: controller.signal});
            if (!response.ok || response.redirected) throw new Error('No disponible');
            content.innerHTML = await response.text();
        } catch (error) {
            if (error.name === 'AbortError') return;
            content.textContent = 'No se pudo cargar el panel. ';
            const fallback = document.createElement('a');
            fallback.href = fallbackHref;
            fallback.textContent = 'Abrir página completa';
            content.append(fallback);
        }
    }
    document.querySelectorAll('[data-noc-panel]').forEach(link => {
        link.addEventListener('click', async event => {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || !drawer.showModal) return;
            event.preventDefault();
            opener = link;
            if (!drawer.open) drawer.showModal();
            document.body.classList.add('noc-drawer-open');
            const url = new URL(link.href);
            url.searchParams.set('panel', '1');
            await cargarPanel(url, link.href);
        });
    });
    content.addEventListener('submit', async event => {
        const form = event.target.closest('[data-noc-history-filter]');
        if (!form) return;
        event.preventDefault();
        const url = new URL(form.action);
        url.search = new URLSearchParams(new FormData(form)).toString();
        const fallback = new URL(url);
        fallback.searchParams.delete('panel');
        url.searchParams.set('panel', '1');
        await cargarPanel(url, fallback.href);
        if (drawer.open) {
            content.querySelector('#panel-bitacora')?.scrollIntoView({block: 'start'});
            content.querySelector('[data-notifications-filter]')?.focus({preventScroll: true});
        }
    });
    document.getElementById('noc-drawer-close').addEventListener('click', () => drawer.close());
    drawer.addEventListener('close', () => {
        controller?.abort();
        document.body.classList.remove('noc-drawer-open');
        opener?.focus();
    });
    drawer.addEventListener('click', event => { if (event.target === drawer && event.offsetX < 0) drawer.close(); });
    const sync = document.getElementById('incident-sync-form');
    sync?.addEventListener('submit', () => {
        const button = document.getElementById('incident-sync-button');
        button.disabled = true;
        button.textContent = 'Sincronizando…';
    });
    let seconds = 60;
    const counter = document.getElementById('incident-refresh-countdown');
    window.setInterval(() => {
        // Evitar interrumpir la consulta del detalle o la edición de filtros.
        if (drawer.open || document.querySelector('.noc-advanced[open]') || document.activeElement?.closest('#noc-filters') || document.hidden) return;
        seconds -= 1;
        counter.textContent = seconds;
        if (seconds <= 0) window.location.reload();
    }, 1000);
})();
