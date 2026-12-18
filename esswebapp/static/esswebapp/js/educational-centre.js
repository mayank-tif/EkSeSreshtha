/* ================================================================
   EK SE SRESHTHA - EDUCATIONAL CENTRE PAGE SCRIPT
   ---------------------------------------------------------------
   Manages Educational Centres: fetch, search, pagination,
   and CRUD via API calls. Uses common.js utilities.
   Cascading dropdowns: District -> Vidhan Sabha -> Panchayat -> Village
   Map pin picker for latitude/longitude
   ================================================================ */

// ── State ─────────────────────────────────────────────────────────
const state = {
    page: 1,
    pageSize: AppConfig.pageSize,
    search: '',
    locationStatus: '',      // '' = all, otherwise VERIFIED / PENDING
    regionalAdminId: '',     // '' = all, otherwise RA user ID
    centreStatus: '',        // '' = all, otherwise 'Active' / 'Inactive'
    editingId: null
};

// ── DOM References ────────────────────────────────────────────────
const els = {
    get search() { return document.getElementById('centre-search'); },
    get statusFilter() { return document.getElementById('centre-status-filter'); },
    get locationFilter() { return document.getElementById('centre-location-filter'); },
    get raFilter() { return document.getElementById('centre-ra-filter'); },
    get exportBtn() { return document.getElementById('export-centres-btn'); },
    get tbody() { return document.getElementById('centre-tbody'); },
    get count() { return document.getElementById('centre-count'); },
    get pagination() { return document.getElementById('centre-pagination'); },
    get pageNumbers() { return document.getElementById('centre-page-numbers'); },
    get total() { return document.getElementById('centre-total-centres'); },
    get start() { return document.getElementById('centre-pagination-start'); },
    get end() { return document.getElementById('centre-pagination-end'); },

    // Modal elements
    get modal() { return document.getElementById('centre-modal'); },
    get viewModal() { return document.getElementById('centre-view-modal'); },
    get form() { return document.getElementById('centre-form'); },
    get modalTitle() { return document.getElementById('centre-modal-title'); },
    get name() { return document.getElementById('centre-name'); },
    get startDate() { return document.getElementById('centre-start-date'); },
    get address() { return document.getElementById('centre-address'); },
    get lat() { return document.getElementById('centre-lat'); },
    get lng() { return document.getElementById('centre-lng'); },
    get district() { return document.getElementById('centre-district'); },
    get vs() { return document.getElementById('centre-vs'); },
    get panchayat() { return document.getElementById('centre-panchayat'); },
    get village() { return document.getElementById('centre-village'); },
    get ra() { return document.getElementById('centre-ra'); },
    get teacher() { return document.getElementById('centre-teacher'); },
    get editingId() { return document.getElementById('centre-editing-id'); },
    get addBtn() { return document.getElementById('add-centre-btn'); },
    get viewBody() { return document.getElementById('centre-view-body'); }
};

// ── Init ──────────────────────────────────────────────────────────
async function init() {
    // Set default start date to today
    if (els.startDate) {
        const today = new Date().toISOString().split('T')[0];
        els.startDate.value = today;
    }

    await loadDistrictDropdown();
    await loadRegionalAdminDropdown();
    await loadTeacherDropdown();
    await fetchAndRender();
    bindEvents();
    // initMapPicker() moved to openAddModal/openEditModal - map needs visible container
}

// Handle case where DOMContentLoaded already fired
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
} else {
    init().catch(err => console.error('Init error:', err));
}

// ── Event Bindings ────────────────────────────────────────────────
function bindEvents() {
    // Search with debounce
    if (els.search) {
        let debounceTimer;
        els.search.addEventListener('input', () => {
            clearTimeout(debounceTimer);
            debounceTimer = setTimeout(() => {
                state.page = 1;
                state.search = els.search.value.trim().toLowerCase();
                fetchAndRender();
            }, AppConfig.debounceDelay);
        });
    }

    // Form submit
    if (els.form) els.form.addEventListener('submit', handleFormSubmit);

    // Status filter (active/inactive)
    if (els.statusFilter) {
        els.statusFilter.addEventListener('change', () => {
            state.page = 1;
            state.centreStatus = els.statusFilter.value || '';
            fetchAndRender();
        });
    }

    // Location verification filter (default empty = every centre)
    if (els.locationFilter) {
        els.locationFilter.addEventListener('change', () => {
            state.page = 1;
            state.locationStatus = els.locationFilter.value || '';
            fetchAndRender();
        });
    }

    // Regional Admin filter
    if (els.raFilter) {
        els.raFilter.addEventListener('change', () => {
            state.page = 1;
            state.regionalAdminId = els.raFilter.value || '';
            fetchAndRender();
        });
    }

    // Export button
    if (els.exportBtn) {
        els.exportBtn.addEventListener('click', exportCentres);
    }

    // Add button opens modal
    if (els.addBtn) els.addBtn.addEventListener('click', openAddModal);

    // Modal close buttons
    document.querySelectorAll('[data-close-modal]').forEach(btn => {
        btn.addEventListener('click', () => {
            closeModal(els.modal);
            closeModal(els.viewModal);
        });
    });

    // Event delegation for edit/view/delete/activate buttons
    document.addEventListener('click', async (e) => {
        // Edit button
        const editBtn = e.target.closest('.btn-edit');
        if (editBtn) {
            const id = parseInt(editBtn.dataset.id, 10);
            await openEditModal(id);
            return;
        }

        // View button
        const viewBtn = e.target.closest('.btn-view');
        if (viewBtn) {
            const id = parseInt(viewBtn.dataset.id, 10);
            await openViewModal(id);
            return;
        }

        // Delete button (deactivate)
        const deleteBtn = e.target.closest('.btn-delete');
        if (deleteBtn) {
            const id = parseInt(deleteBtn.dataset.id, 10);
            const name = deleteBtn.dataset.name;
            if (confirm(`Deactivate centre "${name}"? This will deactivate the centre.`)) {
                await deleteCenter(id);
            }
            return;
        }

        // Activate button
        const activateBtn = e.target.closest('.btn-activate');
        if (activateBtn) {
            const id = parseInt(activateBtn.dataset.id, 10);
            const name = activateBtn.dataset.name;
            if (confirm(`Activate centre "${name}"? This will make the centre active.`)) {
                await activateCenter(id);
            }
            return;
        }
    });
}

// ── Map Pin Picker (Google Maps) ────────────────────────────────────
let googleMap = null;
let googleMarker = null;
let placesAutocomplete = null;
let mapsLoaded = false;

function initMapPicker() {
    const canvas = document.getElementById('map-canvas');
    if (!canvas) return;

    // Destroy existing map if any
    if (googleMap) {
        destroyMapPicker();
    }

    // Initialize Google Map centered on India
    googleMap = new google.maps.Map(canvas, {
        center: { lat: 22.9734, lng: 78.6569 },
        zoom: 5,
        mapTypeControl: true,
        streetViewControl: false,
        fullscreenControl: true,
        gestureHandling: 'cooperative'
    });

    // Add Places Autocomplete search box
    const searchInput = document.createElement('input');
    searchInput.type = 'text';
    searchInput.id = 'map-search-input';
    searchInput.placeholder = 'Search location...';
    searchInput.style.cssText = 'background: white; padding: 8px 12px; border: 1px solid #ccc; border-radius: 4px; box-shadow: 0 2px 6px rgba(0,0,0,0.3); font-size: 14px; width: 280px; margin: 10px;';
    
    // Add to map controls
    googleMap.controls[google.maps.ControlPosition.TOP_LEFT].push(searchInput);
    
    // Initialize Places Autocomplete
    placesAutocomplete = new google.maps.places.Autocomplete(searchInput, {
        types: ['geocode'],
        componentRestrictions: { country: 'in' },
        fields: ['geometry', 'formatted_address', 'name']
    });
    
    placesAutocomplete.addListener('place_changed', () => {
        const place = placesAutocomplete.getPlace();
        if (!place.geometry || !place.geometry.location) return;
        
        const lat = place.geometry.location.lat();
        const lng = place.geometry.location.lng();
        
        googleMap.setCenter({ lat, lng });
        googleMap.setZoom(13);
        positionMapPin(lat, lng);
        
        if (els.lat) els.lat.value = lat.toFixed(6);
        if (els.lng) els.lng.value = lng.toFixed(6);
    });

    // Click on map to add/move pin
    googleMap.addListener('click', (e) => {
        const lat = e.latLng.lat();
        const lng = e.latLng.lng();
        
        state.mapPin = { lat, lng };
        positionMapPin(lat, lng);
        
        if (els.lat) els.lat.value = lat.toFixed(6);
        if (els.lng) els.lng.value = lng.toFixed(6);
    });

    // Also update map pin when lat/lng inputs change manually
    if (els.lat) {
        els.lat.addEventListener('change', updateMapPinFromInputs);
    }
    if (els.lng) {
        els.lng.addEventListener('change', updateMapPinFromInputs);
    }
}

function positionMapPin(lat, lng) {
    if (!googleMap) return;
    
    const position = { lat, lng };
    
    if (googleMarker) {
        googleMarker.setPosition(position);
    } else {
        googleMarker = new google.maps.Marker({
            position: position,
            map: googleMap,
            draggable: true,
            title: 'Centre Location'
        });
        
        // Update when marker is dragged
        googleMarker.addListener('dragend', (e) => {
            const lat = e.latLng.lat();
            const lng = e.latLng.lng();
            state.mapPin = { lat, lng };
            if (els.lat) els.lat.value = lat.toFixed(6);
            if (els.lng) els.lng.value = lng.toFixed(6);
        });
    }
    
    googleMap.setCenter(position);
    state.mapPin = { lat, lng };
}

function updateMapPinFromInputs() {
    if (!googleMap) return;
    
    const lat = parseFloat(els.lat?.value);
    const lng = parseFloat(els.lng?.value);
    
    if (!isNaN(lat) && !isNaN(lng)) {
        positionMapPin(lat, lng);
    }
}

function destroyMapPicker() {
    if (googleMarker) {
        googleMarker.setMap(null);
        googleMarker = null;
    }
    if (googleMap) {
        googleMap = null;
    }
    if (placesAutocomplete) {
        placesAutocomplete = null;
    }
}

function initGoogleMaps() {
    mapsLoaded = true;
    console.log('Google Maps API loaded');
}

// Wait for Google Maps to load before initializing
function waitForMaps(callback) {
    if (mapsLoaded && typeof google !== 'undefined' && google.maps) {
        callback();
    } else {
        setTimeout(() => waitForMaps(callback), 50);
    }
}

// Override initMapPicker to wait for Google Maps
const originalInitMapPicker = initMapPicker;
window.initMapPicker = function() {
    waitForMaps(originalInitMapPicker);
};

// ── Cascading Dropdowns ───────────────────────────────────────────
// Uses dropdown APIs from common.js (non-paginated, filtered by user access)
// Guard flag: prevents cascade handlers from firing when values are
// set programmatically (edit modal pre-selection, form reset)
let suppressCascade = false;

// Initialize Select2 on a cascade dropdown and bind a namespaced change
// handler exactly once. Using jQuery 'change.cascade' covers BOTH
// 'select2:select' and 'select2:clear' (Select2 triggers native change).
function initCascadeSelect2(el, placeholder, onChange) {
    if (!el || !$.fn.select2) return;
    if ($(el).data('select2')) {
        $(el).select2('destroy');
    }
    $(el).select2({
        placeholder: placeholder,
        allowClear: true,
        width: '100%'
    });
    if (onChange) {
        $(el).off('change.cascade').on('change.cascade', function () {
            if (!suppressCascade) onChange();
        });
    }
}

// Reset a downstream dropdown to empty/disabled state and re-init
// Select2 so it stays styled (previously Select2 was destroyed but
// never re-created, leaving a broken plain <select>)
function resetChildSelect(el, placeholder, onChange) {
    if (!el) return;
    el.innerHTML = `<option value="">${placeholder}</option>`;
    el.disabled = true;
    initCascadeSelect2(el, placeholder, onChange);
}

// Set a dropdown value without triggering cascade handlers
function setSelectValue(el, value) {
    if (!el) return;
    suppressCascade = true;
    try {
        el.value = value;
        if ($.fn.select2 && $(el).data('select2')) {
            $(el).val(value).trigger('change');
        }
    } finally {
        suppressCascade = false;
    }
}

async function loadDistrictDropdown() {
    showGlobalLoader();
    try {
        const districts = await fetchDistrictsForDropdown(true);

        if (!els.district) return;
        els.district.innerHTML = '<option value="">Select district</option>' +
            districts.map(d => `<option value="${d.id}">${escapeHtml(d.name)}</option>`).join('');

        initCascadeSelect2(els.district, 'Select district', onDistrictChange);
    } catch (e) {
        console.error('Failed to load districts:', e);
        showToast('Failed to load districts', 'error');
    } finally {
        hideGlobalLoader();
    }
}

async function onDistrictChange() {
    const districtId = els.district?.value;

    // Reset all downstream dropdowns (keeps Select2 styling intact)
    resetChildSelect(els.vs, 'Select Vidhan Sabha', onVsChange);
    resetChildSelect(els.panchayat, 'Select Panchayat', onPanchayatChange);
    resetChildSelect(els.village, 'Select Village', null);

    if (!districtId) return;

    showGlobalLoader();
    try {
        const vidhanSabhas = await fetchVidhanSabhasForDropdown(districtId, true);

        if (!els.vs) return;
        els.vs.innerHTML = '<option value="">Select Vidhan Sabha</option>' +
            vidhanSabhas.map(v =>
                `<option value="${v.id}">${escapeHtml(v.name)}</option>`
            ).join('');
        els.vs.disabled = false;
        initCascadeSelect2(els.vs, 'Select Vidhan Sabha', onVsChange);
    } catch (e) {
        console.error('Failed to load Vidhan Sabhas:', e);
        showToast('Failed to load Vidhan Sabhas', 'error');
    } finally {
        hideGlobalLoader();
    }
}

async function onVsChange() {
    const vsId = els.vs?.value;

    resetChildSelect(els.panchayat, 'Select Panchayat', onPanchayatChange);
    resetChildSelect(els.village, 'Select Village', null);

    if (!vsId) return;

    showGlobalLoader();
    try {
        const panchayats = await fetchPanchayatsForDropdown(vsId, true);

        if (!els.panchayat) return;
        els.panchayat.innerHTML = '<option value="">Select Panchayat</option>' +
            panchayats.map(p =>
                `<option value="${p.id}">${escapeHtml(p.name)}</option>`
            ).join('');
        els.panchayat.disabled = false;
        initCascadeSelect2(els.panchayat, 'Select Panchayat', onPanchayatChange);
    } catch (e) {
        console.error('Failed to load Panchayats:', e);
        showToast('Failed to load Panchayats', 'error');
    } finally {
        hideGlobalLoader();
    }
}

async function onPanchayatChange() {
    const panchayatId = els.panchayat?.value;

    resetChildSelect(els.village, 'Select Village', null);

    if (!panchayatId) return;

    showGlobalLoader();
    try {
        const villages = await fetchVillagesForDropdown(panchayatId, true);

        if (!els.village) return;
        els.village.innerHTML = '<option value="">Select Village</option>' +
            villages.map(v =>
                `<option value="${v.id}">${escapeHtml(v.name)}</option>`
            ).join('');
        els.village.disabled = false;
        initCascadeSelect2(els.village, 'Select Village', null);
    } catch (e) {
        console.error('Failed to load Villages:', e);
        showToast('Failed to load Villages', 'error');
    } finally {
        hideGlobalLoader();
    }
}

// Load dropdowns for editing (with pre-selected values).
// Values are set with cascade suppressed, then each cascade is awaited
// sequentially - no setTimeout hacks, no double execution.
async function loadDropdownsForEdit(districtId, vsId, panchayatId, villageId) {
    if (!districtId) return;
    setSelectValue(els.district, districtId);
    await onDistrictChange();

    if (!vsId) return;
    setSelectValue(els.vs, vsId);
    await onVsChange();

    if (!panchayatId) return;
    setSelectValue(els.panchayat, panchayatId);
    await onPanchayatChange();

    if (!villageId) return;
    setSelectValue(els.village, villageId);
}

// Load Regional Admin dropdown
async function loadRegionalAdminDropdown() {
    showGlobalLoader();
    try {
        const regionalAdmins = await fetchRegionalAdminsForDropdown(true);

        // Populate modal dropdown
        if (els.ra) {
            els.ra.innerHTML = '<option value="">Select Regional Admin</option>' +
                regionalAdmins.map(ra =>
                    `<option value="${ra.id}">${escapeHtml(ra.name)}</option>`
                ).join('');

            if ($.fn.select2 && $(els.ra).data('select2')) {
                $(els.ra).select2('destroy');
            }
            if ($.fn.select2) {
                $(els.ra).select2({
                    placeholder: 'Select Regional Admin',
                    allowClear: true,
                    width: '100%'
                });
            }
        }

        // Populate filter dropdown (plain select, no Select2 - matches location filter)
        if (els.raFilter) {
            els.raFilter.innerHTML = '<option value="">All Regional Admins</option>' +
                regionalAdmins.map(ra =>
                    `<option value="${ra.id}">${escapeHtml(ra.name)}</option>`
                ).join('');
        }
    } catch (e) {
        console.error('Failed to load Regional Admins:', e);
    } finally {
        hideGlobalLoader();
    }
}

// Load Teacher dropdown
async function loadTeacherDropdown() {
    showGlobalLoader();
    try {
        const teachers = await fetchTeachersForDropdown(true);

        if (!els.teacher) return;
        els.teacher.innerHTML = '<option value="">Select Teacher</option>' +
            teachers.map(t =>
                `<option value="${t.id}">${escapeHtml(t.name)}</option>`
            ).join('');

        if ($.fn.select2 && $(els.teacher).data('select2')) {
            $(els.teacher).select2('destroy');
        }
        if ($.fn.select2) {
            $(els.teacher).select2({
                placeholder: 'Select Teacher',
                allowClear: true,
                width: '100%'
            });
        }
    } catch (e) {
        console.error('Failed to load Teachers:', e);
    } finally {
        hideGlobalLoader();
    }
}

// ── Fetch & Render ────────────────────────────────────────────────
async function fetchAndRender() {
    console.log('fetchAndRender called, state:', { ...state });
    showGlobalLoader();
    try {
        const params = new URLSearchParams({
            page: state.page,
            page_size: state.pageSize,
            search: state.search
        });
        if (state.locationStatus) params.set('location_status', state.locationStatus);
        if (state.regionalAdminId) params.set('regional_admin', state.regionalAdminId);
        if (state.centreStatus) params.set('status', state.centreStatus);

        const url = getUrl('centres') + '?' + params.toString();
        console.log('Fetching URL:', url);
        const res = await fetch(url, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        const data = await res.json();

        renderTable(data.results || []);
        renderPaginationEl(data);
        if (els.total) els.total.textContent = data.count || 0;
        if (els.start) els.start.textContent = ((state.page - 1) * state.pageSize) + 1;
        if (els.end) els.end.textContent = Math.min(state.page * state.pageSize, data.count || 0);
        if (els.count) els.count.textContent = data.count || 0;
    } catch (e) {
        console.error('Fetch failed:', e);
        showToast('Failed to load Centres', 'error');
    } finally {
        hideGlobalLoader();
    }
}

// ── Location verification badge ───────────────────────────────────
// Anything that is not VERIFIED (including NULL from older rows) reads as
// Pending, so a missing value never shows as "verified" by accident.
function locationBadge(status) {
    const value = String(status || 'PENDING').trim().toUpperCase();
    const verified = value === 'VERIFIED';
    const label = verified ? 'Verified' : 'Pending';
    return `<span class="loc-badge ${verified ? 'loc-verified' : 'loc-pending'}" ` +
           `title="Location verification: ${escapeHtml(value)}">${label}</span>`;
}

function renderTable(items) {
    if (!els.tbody) return;
    if (!items.length) {
        els.tbody.innerHTML = `
            <tr>
                <td colspan="9" class="empty-state-cell">
                    <div class="empty-state">
                        <div class="empty-state-icon">🏫</div>
                        <div class="empty-state-title">No Centres found</div>
                        <div class="empty-state-text">Add one using the "Add Centre" button.</div>
                    </div>
                </td>
            </tr>
        `;
        return;
    }

    els.tbody.innerHTML = items.map((c, i) => {
        const rowNum = (state.page - 1) * state.pageSize + i + 1;
        const isActive = c.status === 'Active';
        return `
            <tr>
                <td class="row-index">${rowNum}</td>
                <td><strong>${escapeHtml(c.center_name || '')}</strong></td>
                <td>${escapeHtml(c.village_name || '—')}</td>
                <td>${escapeHtml(c.assigned_regional_admin_name || 'Unassigned')}</td>
                <td>${escapeHtml(c.assigned_teacher_name || 'Unassigned')}</td>
                <td><span class="count-pill">${c.student_count || 0}</span></td>
                <td>${c.started_date ? formatDate(c.started_date) : '—'}</td>
                <td><span class="status-badge ${isActive ? 'status-active' : 'status-inactive'}">${c.status || '—'}</span></td>
                <td>${locationBadge(c.location_status)}</td>
                <td>${c.location_verified_at ? formatDate(c.location_verified_at) : '—'}</td>
                <td>${escapeHtml(c.location_verified_by_name || '—')}</td>
                <td>
                    <div class="table-actions">
                        <button class="row-action-btn view btn-view" data-id="${c.id}" title="View details">
                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
                        </button>
                        <button class="row-action-btn btn-edit" data-id="${c.id}" title="Edit">
                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>
                        </button>
                        ${isActive
                            ? `<button class="row-action-btn danger btn-delete" data-id="${c.id}" data-name="${escapeHtml(c.center_name)}" title="Deactivate">
                                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-2 14a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2L5 6"/></svg>
                            </button>`
                            : `<button class="row-action-btn success btn-activate" data-id="${c.id}" data-name="${escapeHtml(c.center_name)}" title="Activate">
                                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>
                            </button>`}
                    </div>
                </td>
            </tr>
        `;
    }).join('');
}

function renderPaginationEl(data) {
    if (!els.pagination) return;
    renderPagination({
        currentPage: data.page,
        pageSize: data.page_size,
        totalItems: data.count,
        containerSelector: '#' + els.pagination.id,
        onPageChange: (page) => {
            state.page = page;
            fetchAndRender();
        }
    });
}

// ── Form Submit (Create / Update) ─────────────────────────────────
async function handleFormSubmit(e) {
    e.preventDefault();

    const editingId = els.editingId.value;
    const isEdit = !!editingId;

    const payload = {
        center_name: els.name.value.trim(),
        address: els.address.value.trim(),
        started_date: els.startDate.value || null,
        latitude: els.lat.value === '' ? '' : (els.lat.value ? parseFloat(els.lat.value) : null),
        longitude: els.lng.value === '' ? '' : (els.lng.value ? parseFloat(els.lng.value) : null),
        district_id: els.district.value ? parseInt(els.district.value, 10) : null,
        vidhan_sabha_id: els.vs.value ? parseInt(els.vs.value, 10) : null,
        panchayat_id: els.panchayat.value ? parseInt(els.panchayat.value, 10) : null,
        village_id: els.village.value ? parseInt(els.village.value, 10) : null,
        assigned_regional_admin: els.ra.value ? parseInt(els.ra.value, 10) : null,
        assigned_teachers: els.teacher.value ? parseInt(els.teacher.value, 10) : null,
        class_status: true
    };

    // Validation
    if (!payload.center_name || !payload.address) {
        showToast('Please fill in all required fields.', 'error');
        return;
    }
    if (!payload.district_id || !payload.vidhan_sabha_id || !payload.panchayat_id || !payload.village_id) {
        showToast('Please select District, Vidhan Sabha, Panchayat, and Village.', 'error');
        return;
    }

    showGlobalLoader();
    try {
        const url = getUrl('centres');
        const method = isEdit ? 'PUT' : 'POST';
        const body = isEdit ? { ...payload, id: parseInt(editingId, 10) } : payload;

        const res = await fetch(url, {
            method,
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCsrfToken(),
                'X-Requested-With': 'XMLHttpRequest'
            },
            credentials: 'same-origin',
            body: JSON.stringify(body)
        });
        const data = await res.json();
        console.log('API Response:', res.status, res.ok, data);

        if (res.ok || res.status === 201) {
            showToast(isEdit ? 'Centre updated' : 'Centre created', 'success');
            closeModal(els.modal);
            resetForm();
            fetchAndRender();
        } else {
            showToast(data.detail || 'Operation failed', 'error');
        }
    } catch (e) {
        console.error('Submit error:', e);
        showToast('Request failed', 'error');
    } finally {
        hideGlobalLoader();
    }
}

// ── Edit / View / Delete ──────────────────────────────────────────
async function openEditModal(id) {
    showGlobalLoader();
    try {
        const url = getUrl('centres') + '?id=' + id;
        const res = await fetch(url, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Failed to fetch');

        resetForm();
        if (els.modalTitle) els.modalTitle.textContent = 'Edit Educational Centre';
        els.editingId.value = data.id;

        els.name.value = data.center_name || '';
        els.startDate.value = data.started_date ? data.started_date.split('T')[0] : '';
        els.address.value = data.address || '';
        els.lat.value = data.latitude || '';
        els.lng.value = data.longitude || '';

        // Load cascading dropdowns with pre-selected values
        await loadDropdownsForEdit(data.district_id, data.vidhan_sabha_id, data.panchayat_id, data.village_id);

        // Open modal first (map needs visible container)
        openModal(els.modal);
        
        // Initialize map after modal is visible
        initMapPicker();
        
        // Position map pin
        if (data.latitude && data.longitude) {
            positionMapPin(parseFloat(data.latitude), parseFloat(data.longitude));
        }

        if (els.name) els.name.focus();

        // Set dropdown values AFTER modal is open (required for Select2 dropdownParent)
        // API returns assigned_regional_admin as object (regional_admin_obj) or ID
        let raId = data.assigned_regional_admin;
        if (raId && typeof raId === 'object') {
            raId = raId.id;
        }
        if (raId) {
            setSelectValue(els.ra, raId);
        }

        let teacherId = data.assigned_teachers;
        if (teacherId && typeof teacherId === 'object') {
            teacherId = teacherId.id;
        }
        if (teacherId) {
            setSelectValue(els.teacher, teacherId);
        }
    } catch (e) {
        console.error('Edit fetch failed:', e);
        showToast('Failed to load Centre details', 'error');
    } finally {
        hideGlobalLoader();
    }
}

async function openViewModal(id) {
    showGlobalLoader();
    try {
        const url = getUrl('centres') + '?id=' + id;
        const res = await fetch(url, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Failed to fetch');

        const html = `
            <div class="centre-details">

                <!-- Header banner -->
                <div class="centre-details-hero">
                    <div class="centre-details-hero-icon">
                        <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2"><path d="M3 21h18M5 21V7l7-4 7 4v14"/></svg>
                    </div>
                    <div class="centre-details-hero-info">
                        <h2>${escapeHtml(data.center_name || '')}</h2>
                        <p>Started ${data.started_date ? formatDate(data.started_date) : '—'}</p>
                    </div>
                    <div class="centre-details-hero-stat">
                        <div class="centre-details-hero-stat-number">${data.student_count || 0}</div>
                        <div class="centre-details-hero-stat-label">Students</div>
                    </div>
                </div>

                <!-- Location grid -->
                <div class="centre-details-section">
                    <h4>Location</h4>
                    <div class="centre-info-grid">
                        <div class="centre-info-item">
                            <div class="centre-info-label">District</div>
                            <div class="centre-info-value">${escapeHtml(data.district_name || '—')}</div>
                        </div>
                        <div class="centre-info-item">
                            <div class="centre-info-label">Vidhan Sabha</div>
                            <div class="centre-info-value">${escapeHtml(data.vidhan_sabha_name || '—')}</div>
                        </div>
                        <div class="centre-info-item">
                            <div class="centre-info-label">Panchayat</div>
                            <div class="centre-info-value">${escapeHtml(data.panchayat_name || '—')}</div>
                        </div>
                        <div class="centre-info-item">
                            <div class="centre-info-label">Village</div>
                            <div class="centre-info-value">${escapeHtml(data.village_name || '—')}</div>
                        </div>
                        <div class="centre-info-item">
                            <div class="centre-info-label">Coordinates</div>
                            <div class="centre-info-value">${data.latitude && data.longitude
                                ? `${parseFloat(data.latitude).toFixed(6)}°, ${parseFloat(data.longitude).toFixed(6)}°`
                                : '—'}</div>
                        </div>
                    </div>
                </div>

                <!-- Staff assignments -->
                <div class="centre-details-section">
                    <h4>Assigned Staff</h4>
                    <div class="centre-info-grid">
                        <div class="centre-info-item">
                            <div class="centre-info-label">Regional Admin</div>
                            <div class="centre-info-value">${escapeHtml(data.assigned_regional_admin_name || 'Unassigned')}</div>
                        </div>
                        <div class="centre-info-item">
                            <div class="centre-info-label">Teacher</div>
                            <div class="centre-info-value">${escapeHtml(data.assigned_teacher_name || 'Unassigned')}</div>
                        </div>
                    </div>
                </div>
            </div>
        `;

        if (els.viewBody) els.viewBody.innerHTML = html;
        openModal(els.viewModal);
    } catch (e) {
        console.error('View fetch failed:', e);
        showToast('Failed to load Centre details', 'error');
    } finally {
        hideGlobalLoader();
    }
}

async function deleteCenter(id) {
    showGlobalLoader();
    try {
        const url = getUrl('centres');
        const res = await fetch(url, {
            method: 'DELETE',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCsrfToken(),
                'X-Requested-With': 'XMLHttpRequest'
            },
            credentials: 'same-origin',
            body: JSON.stringify({ id })
        });
        const data = await res.json();

        if (res.ok) {
            showToast('Centre deactivated', 'success');
            fetchAndRender();
        } else {
            showToast(data.detail || 'Delete failed', 'error');
        }
    } catch (e) {
        console.error('Delete error:', e);
        showToast('Request failed', 'error');
    } finally {
        hideGlobalLoader();
    }
}

// Activate a deactivated centre - calls dedicated activate endpoint
async function activateCenter(id) {
    showGlobalLoader();
    try {
        const url = getUrl('centres') + '?action=activate';
        const res = await fetch(url, {
            method: 'PATCH',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCsrfToken(),
                'X-Requested-With': 'XMLHttpRequest'
            },
            credentials: 'same-origin',
            body: JSON.stringify({ id })
        });
        const data = await res.json();

        if (res.ok) {
            showToast('Centre activated', 'success');
            fetchAndRender();
        } else {
            showToast(data.detail || 'Activate failed', 'error');
        }
    } catch (e) {
        console.error('Activate error:', e);
        showToast('Request failed', 'error');
    } finally {
        hideGlobalLoader();
    }
}

// Export centres to Excel (XLSX) with formatting
function exportCentres() {
    // Build URL with current filters but no pagination
    const params = new URLSearchParams({
        page: 1,
        page_size: 200000,
        search: state.search,
        export: 1
    });
    if (state.locationStatus) params.set('location_status', state.locationStatus);
    if (state.regionalAdminId) params.set('regional_admin', state.regionalAdminId);
    if (state.centreStatus) params.set('status', state.centreStatus);

    const url = getUrl('centres') + '?' + params.toString();
    
    showGlobalLoader();
    fetch(url, {
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
        credentials: 'same-origin'
    })
    .then(res => res.json())
    .then(data => {
        const items = data.results || [];
        if (!items.length) {
            showToast('No centres to export', 'warning');
            return;
        }

        // Define headers - only columns visible in UI table
        const headers = [
            'Centre Name',
            'Village',
            'Regional Admin',
            'Assigned Teacher',
            'Students',
            'Started',
            'Status',
            'Location Status',
            'Verified At',
            'Verified By'
        ];

        // Convert items to rows - only UI columns
        const rows = items.map(c => [
            c.center_name || '',
            c.village_name || '',
            c.assigned_regional_admin_name || 'Unassigned',
            c.assigned_teacher_name || 'Unassigned',
            c.student_count || 0,
            c.started_date ? formatDate(c.started_date) : '',
            c.status || '',
            c.location_status || '',
            c.location_verified_at ? formatDate(c.location_verified_at) : '',
            c.location_verified_by_name || ''
        ]);

        // Create workbook and worksheet
        const wb = XLSX.utils.book_new();
        const ws = XLSX.utils.aoa_to_sheet([headers, ...rows]);

        // Style header row
        const headerStyle = {
            font: { bold: true, color: { rgb: 'FFFFFF' }, size: 12 },
            fill: { patternType: 'solid', fgColor: { rgb: '1E40AF' } },
            alignment: { horizontal: 'center', vertical: 'center', wrapText: true },
            border: {
                top: { style: 'thin', color: { rgb: 'FFFFFF' } },
                bottom: { style: 'thin', color: { rgb: 'FFFFFF' } },
                left: { style: 'thin', color: { rgb: 'FFFFFF' } },
                right: { style: 'thin', color: { rgb: 'FFFFFF' } }
            }
        };

        const dataStyle = {
            alignment: { horizontal: 'left', vertical: 'center', wrapText: true },
            fill: { patternType: 'solid', fgColor: { rgb: 'F3F7FC' } },
            border: {
                bottom: { style: 'thin', color: { rgb: 'D7E1EF' } }
            }
        };

        const alternateDataStyle = {
            ...dataStyle,
            fill: { patternType: 'solid', fgColor: { rgb: 'FFFFFF' } }
        };

        const centerAlignStyle = {
            ...dataStyle,
            alignment: { horizontal: 'center', vertical: 'center', wrapText: true }
        };
        const alternateCenterAlignStyle = {
            ...alternateDataStyle,
            alignment: { horizontal: 'center', vertical: 'center', wrapText: true }
        };
        const activeStyle = {
            ...centerAlignStyle,
            font: { bold: true, color: { rgb: '15803D' } },
            fill: { patternType: 'solid', fgColor: { rgb: 'DCFCE7' } }
        };
        const inactiveStyle = {
            ...alternateCenterAlignStyle,
            font: { bold: true, color: { rgb: 'B91C1C' } },
            fill: { patternType: 'solid', fgColor: { rgb: 'FEE2E2' } }
        };
        const verifiedStyle = {
            ...centerAlignStyle,
            font: { bold: true, color: { rgb: '15803D' } },
            fill: { patternType: 'solid', fgColor: { rgb: 'DCFCE7' } }
        };
        const pendingStyle = {
            ...alternateCenterAlignStyle,
            font: { bold: true, color: { rgb: 'B45309' } },
            fill: { patternType: 'solid', fgColor: { rgb: 'FEF3C7' } }
        };

        // Apply header styles
        const colCount = headers.length;
        for (let col = 0; col < colCount; col++) {
            const cellAddr = XLSX.utils.encode_cell({ r: 0, c: col });
            ws[cellAddr].s = headerStyle;
        }

        // Apply alternating row fills and status colors.
        for (let rowIdx = 0; rowIdx < rows.length; rowIdx++) {
            const excelRow = rowIdx + 1;
            const isAlternate = rowIdx % 2 === 1;
            for (let col = 0; col < colCount; col++) {
                const cellAddr = XLSX.utils.encode_cell({ r: excelRow, c: col });
                if (!ws[cellAddr]) continue;

                let style = isAlternate ? alternateDataStyle : dataStyle;
                if (col === 4 || col === 5 || col === 6 || col === 7) {
                    style = isAlternate ? alternateCenterAlignStyle : centerAlignStyle;
                }
                if (col === 6) {
                    style = rows[rowIdx][col] === 'Active' ? activeStyle : inactiveStyle;
                } else if (col === 7) {
                    style = rows[rowIdx][col] === 'VERIFIED' ? verifiedStyle : pendingStyle;
                }
                ws[cellAddr].s = style;
            }
        }

        ws['!cols'] = [
            { wch: 32 }, { wch: 22 }, { wch: 24 }, { wch: 24 }, { wch: 12 },
            { wch: 14 }, { wch: 14 }, { wch: 18 }, { wch: 20 }, { wch: 24 }
        ];

        // Freeze header row
        ws['!freeze'] = { xSplit: 0, ySplit: 1 };

        // Add worksheet to workbook
        XLSX.utils.book_append_sheet(wb, ws, 'Educational Centres');

        // Generate and download
        const wbout = XLSX.write(wb, { bookType: 'xlsx', type: 'array' });
        const blob = new Blob([wbout], { type: 'application/octet-stream' });
        const link = document.createElement('a');
        const downloadUrl = URL.createObjectURL(blob);
        const fileName = `centres_export_${new Date().toISOString().split('T')[0]}.xlsx`;
        link.setAttribute('href', downloadUrl);
        link.setAttribute('download', fileName);
        link.style.visibility = 'hidden';
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(downloadUrl);

        showToast(`Exported ${items.length} centres to Excel`, 'success');
    })
    .catch(e => {
        console.error('Export failed:', e);
        showToast('Export failed', 'error');
    })
    .finally(() => {
        hideGlobalLoader();
    });
}

// ── Reset / Open / Close Modal ────────────────────────────────────
function openAddModal() {
    resetForm();
    if (els.modalTitle) els.modalTitle.textContent = 'Add Educational Centre';
    // Set default start date to today
    if (els.startDate) {
        const today = new Date().toISOString().split('T')[0];
        els.startDate.value = today;
    }
    openModal(els.modal);
    // Initialize map after modal is visible
    initMapPicker();
}

function resetForm() {
    if (els.form) els.form.reset();
    if (els.editingId) els.editingId.value = '';
    if (els.modalTitle) els.modalTitle.textContent = 'Add Educational Centre';

    // Reset map pin
    // Reset map
    destroyMapPicker();
    
    // Reset cascading dropdowns (suppressed so no cascade/API calls fire)
    setSelectValue(els.district, '');
    resetChildSelect(els.vs, 'Select Vidhan Sabha', onVsChange);
    resetChildSelect(els.panchayat, 'Select Panchayat', onPanchayatChange);
    resetChildSelect(els.village, 'Select Village', null);

    // Reset RA and Teacher dropdowns
    setSelectValue(els.ra, '');
    setSelectValue(els.teacher, '');

    // Set default start date
    if (els.startDate) {
        const today = new Date().toISOString().split('T')[0];
        els.startDate.value = today;
    }
}

function openModal(modal) {
    if (!modal) return;
    const el = typeof modal === 'string' ? document.getElementById(modal) : modal;
    if (!el) return;
    el.classList.add('active');
    document.body.style.overflow = 'hidden';
}

function closeModal(modal) {
    if (!modal) return;
    const el = typeof modal === 'string' ? document.getElementById(modal) : modal;
    if (!el) return;
    el.classList.remove('active');
    document.body.style.overflow = '';
}