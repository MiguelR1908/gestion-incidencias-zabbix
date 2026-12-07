document.addEventListener('DOMContentLoaded', () => {
    const detalle = document.getElementById('incident-detail-page');
    if (detalle?.dataset.actionErrors === 'true') {
        document.getElementById('accion')?.scrollIntoView({block: 'start'});
    }
});
document.addEventListener('change', event => {
    if (event.target.matches('[data-notifications-filter]')) event.target.form.requestSubmit();
});
