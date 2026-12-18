/* ================================================================
   EK SE SRESHTHA - CLASS ATTENDANCE LOGS PAGE SCRIPT
   ---------------------------------------------------------------
   Date-centric class attendance logs with:
   - Single date filter, center filter, teacher filter, status filter
   - Table per center with: Centre, Teacher, Class Time, Status, Present, Absent, Location, Gross Hours
   - Status badges with info tooltips (like Keka)
   - Location link to open Google Maps modal
   - Detail modal with student attendance breakdown
   ================================================================ */

// Teacher-leave approval status codes (match TeacherLeaves.APPROVAL_STATUS_CHOICES)
const LEAVE_STATUS_LABELS = { 1: 'Approved', 2: 'Pending', 3: 'Rejected', 4: 'Cancelled' };
const LEAVE_STATUS_BADGES = { 1: 'badge-success', 2: 'badge-warning', 3: 'badge-danger', 4: 'badge-secondary' };

// ── State ─────────────────────────────────────────────────────────
const state = {
    page: 1,
    pageSize: 100,
    search: '',
    date: '',
    centerId: '',
    teacherId: '',
    regionalAdminId: '',
    statusFilter: '',
    totalLogs: 0,
    totalPages: 0,
    currentMap: null,
    currentMapMarker: null,
    currentTab: 'holidays' // 'holidays' or 'teacher-leaves'
};

// ── Google Maps Async Loading ─────────────────────────────────────
// ── SheetJS Library Load Check ──────────────────────────────────
function loadSheetJS() {
    return new Promise((resolve, reject) => {
        if (typeof XLSX !== 'undefined') {
            resolve();
            return;
        }
        const script = document.createElement('script');
        script.src = 'https://cdn.sheetjs.com/xlsx-0.20.3/package/dist/xlsx.full.min.js';
        script.onload = () => resolve();
        script.onerror = () => reject(new Error('Failed to load SheetJS'));
        document.head.appendChild(script);
    });
}

let mapsLoaded = false;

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

// ── DOM References ────────────────────────────────────────────────
const els = {
    get date() { return document.getElementById('logs-date'); },
    get regionalAdminFilter() { return document.getElementById('logs-regional-admin-filter'); },
    get centerFilter() { return document.getElementById('logs-center-filter'); },
    get teacherFilter() { return document.getElementById('logs-teacher-filter'); },
    get statusFilter() { return document.getElementById('logs-status-filter'); },
    get search() { return document.getElementById('logs-search'); },
    get tbody() { return document.getElementById('logs-tbody'); },
    get pagination() { return document.getElementById('logs-pagination'); },
    get pageNumbers() { return document.getElementById('logs-page-numbers'); },
    get total() { return document.getElementById('logs-total-logs'); },
    get start() { return document.getElementById('logs-pagination-start'); },
    get end() { return document.getElementById('logs-pagination-end'); },
    get prevPage() { return document.getElementById('logs-prev-page'); },
    get nextPage() { return document.getElementById('logs-next-page'); },
    get mapModal() { return document.getElementById('map-modal'); },
    get mapClassName() { return document.getElementById('map-modal-class-name'); },
    get mapCenterInfo() { return document.getElementById('map-modal-center-info'); },
    get mapCoordinates() { return document.getElementById('map-modal-coordinates'); },
    get holidayCount() { return document.getElementById('count-holiday'); },
    get teacherLeaveCount() { return document.getElementById('count-teacher-leave'); },
    get holidayDetailModal() { return document.getElementById('holiday-detail-modal'); },
    get holidayDetailDate() { return document.getElementById('holiday-detail-date'); },
    get holidayDetailTbody() { return document.getElementById('holiday-detail-tbody'); },
    get holidayDetailEmpty() { return document.getElementById('holiday-detail-empty'); },
    get teacherLeaveDetailModal() { return document.getElementById('teacher-leave-detail-modal'); },
    get teacherLeaveDetailDate() { return document.getElementById('teacher-leave-detail-date'); },
    get teacherLeaveDetailTbody() { return document.getElementById('teacher-leave-detail-tbody'); },
    get teacherLeaveDetailEmpty() { return document.getElementById('teacher-leave-detail-empty'); },
    get studentDetailModal() { return document.getElementById('student-detail-modal'); },
    get studentDetailTitle() { return document.getElementById('student-detail-title'); },
    get studentDetailBody() { return document.getElementById('student-detail-body'); }
};

// Summary counter element IDs
const SUMMARY_IDS = {
    total: 'count-total',
    in_progress: 'count-in_progress',
    completed: 'count-completed',
    completed_no_attendance: 'count-completed_no_attendance',
    active_ended: 'count-active_ended',
    active_ended_no_att: 'count-active_ended_no_att',
    cancelled: 'count-cancelled',
    holiday: 'count-holiday',
    sunday: 'count-sunday',
    not_started: 'count-not_started',
    no_class: 'count-no_class',
    total_students: 'count-total-students',
    total_students_in_class: 'count-total-students-in-class',
    total_present: 'count-total-present',
    total_absent: 'count-total-absent'
};

// ── Status Config (Keka-style) ────────────────────────────────────
const STATUS_CONFIG = {
    completed: {
        label: 'Completed',
        color: '#16a34a',
        icon: '✓',
        className: 'status-completed'
    },
    completed_no_attendance: {
        label: 'Completed (No Attendance)',
        color: '#f59e0b',
        icon: '⚠',
        className: 'status-completed_no_attendance'
    },
    in_progress: {
        label: 'In Progress',
        color: '#8b5cf6',
        icon: '▶',
        className: 'status-in_progress'
    },
    active_ended: {
        label: 'Ended (Not Closed)',
        color: '#3b82f6',
        icon: '⏱',
        className: 'status-active_ended'
    },
    active_ended_no_att: {
        label: 'Not Ended (No Attendance)',
        color: '#3b82f6',
        icon: '⏱',
        className: 'status-active_ended'
    },
    cancelled: {
        label: 'Cancelled',
        color: '#dc2626',
        icon: '✕',
        className: 'status-cancelled'
    },
    holiday: {
        label: 'Holiday',
        color: '#f59e0b',
        icon: '🎉',
        className: 'status-holiday'
    },
    sunday: {
        label: 'Sunday',
        color: '#6b7280',
        icon: '☀',
        className: 'status-sunday'
    },
    not_started: {
        label: 'Not Started',
        color: '#6b7280',
        icon: '—',
        className: 'status-not_started'
    },
    no_class: {
        label: 'Class Not Held',
        color: '#6b7280',
        icon: '—',
        className: 'status-no_class'
    },
    unknown: {
        label: 'Unknown',
        color: '#6b7280',
        icon: '?',
        className: 'status-unknown'
    }
};

// ── Utility Functions ─────────────────────────────────────────────
function escapeHtml(text) {
    if (!text) return '';
    return String(text)
        .replace(/&/g, '&')
        .replace(/</g, '<')
        .replace(/>/g, '>')
        .replace(/"/g, '"')
        .replace(/'/g, '&#039;');
}

function formatDateTime(isoString) {
    if (!isoString) return '—';
    try {
        const date = new Date(isoString);
        if (isNaN(date.getTime())) return '—';
        
        const timeStr = date.toLocaleTimeString('en-US', { 
            hour: 'numeric', 
            minute: '2-digit', 
            hour12: true 
        });
        const dateStr = date.toLocaleDateString('en-GB', { 
            day: '2-digit', 
            month: 'short', 
            year: '2-digit' 
        });
        
        return `<div class="datetime-stack">
            <span class="datetime-time">${timeStr}</span>
            <span class="datetime-date">${dateStr}</span>
        </div>`;
    } catch {
        return '—';
    }
}

function formatTimeOnly(isoString) {
    if (!isoString) return '—';
    try {
        const date = new Date(isoString);
        if (isNaN(date.getTime())) return '—';
        return date.toLocaleTimeString('en-US', { 
            hour: 'numeric', 
            minute: '2-digit', 
            hour12: true 
        });
    } catch {
        return '—';
    }
}

function formatDateOnly(isoString) {
    if (!isoString) return '—';
    try {
        const date = new Date(isoString);
        if (isNaN(date.getTime())) return '—';
        return date.toLocaleDateString('en-GB', { 
            day: '2-digit', 
            month: 'short', 
            year: '2-digit' 
        });
    } catch {
        return '—';
    }
}

function showToast(message, type = 'info') {
    console.log(`[${type.toUpperCase()}] ${message}`);
}


function getUrl(name) {
    const urls = {
        'class-attendance-logs': '/attendance/class-logs/',
        'center-dropdown-list': '/centres/dropdown-list/',
        'teacher-dropdown-list': '/teacher/dropdown-list/',
        'regional-admin-dropdown-list': '/regional-admin/dropdown-list/'
    };
    return urls[name] || '#';
}

function openModal(modal) {
    if (!modal) return;
    modal.classList.add('active');
    document.body.style.overflow = 'hidden';
}

function closeModal(modal) {
    // Accept either a DOM element or a modal ID string (for compatibility with common.js)
    const modalEl = typeof modal === 'string' ? document.getElementById(modal) : modal;
    if (!modalEl) return;
    modalEl.classList.remove('active');
    document.body.style.overflow = '';
    
    // Clean up map if closing map modal
    if (modalEl === els.mapModal && state.currentMap) {
        state.currentMap = null;
        state.currentMapMarker = null;
    }
}

let summaryRenderVersion = 0;
let summaryRequestVersion = 0;
let tableRequestVersion = 0;

// ── Init ──────────────────────────────────────────────────────────
async function init() {
    // Set default date (today)
    const today = new Date();
    
    if (els.date) els.date.value = today.toISOString().split('T')[0];
    
    state.date = els.date?.value || '';
    
    bindEvents();
    setSummaryLoading();
    setTableLoading();

    const initialLoads = [
        loadRegionalAdminDropdown(),
        loadCenterDropdown(),
        loadTeacherDropdown(),
        fetchAndRender()
    ];
    await Promise.all(initialLoads);

    if (state.date) {
        fetchHolidayAndLeaveCounts(state.date);
    }
}

// Handle case where DOMContentLoaded already fired
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
} else {
    init().catch(err => console.error('Init error:', err));
}

// ── Event Bindings ────────────────────────────────────────────────
function bindEvents() {
    // Date
    if (els.date) {
        els.date.addEventListener('change', () => {
            state.page = 1;
            state.date = els.date.value;
            fetchAndRender();
            fetchHolidayAndLeaveCounts(state.date);
        });
    }
    
    // Regional Admin filter
    if (els.regionalAdminFilter) {
        els.regionalAdminFilter.addEventListener('change', () => {
            state.page = 1;
            state.regionalAdminId = els.regionalAdminFilter.value;
            state.centerId = '';
            state.teacherId = '';
            // Reset center and teacher dropdowns
            if (els.centerFilter) els.centerFilter.value = '';
            if (els.teacherFilter) els.teacherFilter.value = '';
            // Load centers for selected regional admin
            loadCenterDropdown(state.regionalAdminId);
            fetchAndRender();
        });
    }
    
    // Center filter
    if (els.centerFilter) {
        els.centerFilter.addEventListener('change', () => {
            state.page = 1;
            state.centerId = els.centerFilter.value;
            state.teacherId = '';
            // Reset teacher dropdown
            if (els.teacherFilter) els.teacherFilter.value = '';
            // Load teachers for selected center
            loadTeacherDropdown(state.centerId);
            fetchAndRender();
        });
    }
    
    // Teacher filter
    if (els.teacherFilter) {
        els.teacherFilter.addEventListener('change', () => {
            state.page = 1;
            state.teacherId = els.teacherFilter.value;
            fetchAndRender();
        });
    }
    
    // Status filter
    if (els.statusFilter) {
        els.statusFilter.addEventListener('change', () => {
            state.page = 1;
            state.statusFilter = els.statusFilter.value;
            fetchAndRender();
        });
    }
    
    // Search with debounce
    if (els.search) {
        let debounceTimer;
        els.search.addEventListener('input', () => {
            clearTimeout(debounceTimer);
            debounceTimer = setTimeout(() => {
                state.page = 1;
                state.search = els.search.value.trim().toLowerCase();
                fetchAndRender();
            }, 300);
        });
    }
    
    // Page Size
    const pageSizeEl = document.getElementById('logs-page-size');
    if (pageSizeEl) {
        pageSizeEl.addEventListener('change', () => {
            state.page = 1;
            state.pageSize = parseInt(pageSizeEl.value) || 100;
            fetchAndRender();
        });
    }
    
    // Pagination
    if (els.prevPage) {
        els.prevPage.addEventListener('click', () => {
            if (state.page > 1) {
                state.page--;
                fetchAndRender();
            }
        });
    }
    
    if (els.nextPage) {
        els.nextPage.addEventListener('click', () => {
            if (state.page < state.totalPages) {
                state.page++;
                fetchAndRender();
            }
        });
    }
    
    // Export button
    const exportBtn = document.getElementById('btn-export-logs');
    if (exportBtn) {
        exportBtn.addEventListener('click', exportClassLogs);
    }
    
    // Modal close buttons
    document.querySelectorAll('[data-close-modal]').forEach(btn => {
        btn.addEventListener('click', (e) => {
            const modal = e.target.closest('.modal-backdrop');
            if (modal) closeModal(modal);
        });
    });
    
    // Click outside modal to close
    document.querySelectorAll('.modal-backdrop').forEach(modal => {
        modal.addEventListener('click', (e) => {
            if (e.target === modal) closeModal(modal);
        });
    });
}

// ── Summary Fetching ──────────────────────────────────────────────
async function fetchSummary() {
    const requestVersion = ++summaryRequestVersion;
    setSummaryLoading();
    try {
        const params = new URLSearchParams({
            action: 'class_log_summary',
            page_size: 1
        });
        
        if (state.search) params.append('search', state.search);
        if (state.date) params.append('date', state.date);
        if (state.regionalAdminId) params.append('regional_admin_id', state.regionalAdminId);
        if (state.centerId) params.append('center_id', state.centerId);
        if (state.teacherId) params.append('teacher_id', state.teacherId);
        if (state.statusFilter) params.append('status', state.statusFilter);
        
        const url = getUrl('class-attendance-logs') + '?' + params.toString();
        const res = await fetch(url, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Failed to fetch summary');
        
        if (requestVersion === summaryRequestVersion) updateSummary(data);
    } catch (e) {
        console.error('Summary fetch failed:', e);
        if (requestVersion === summaryRequestVersion) updateSummary({});
    }
}

function setSummaryLoading() {
    summaryRenderVersion++;
    Object.entries(SUMMARY_IDS).forEach(([key, id]) => {
        if (key === 'holiday' || key === 'teacher_leave') return;
        setSummaryCountLoading(id);
    });
}

function setSummaryCountLoading(id) {
    const element = document.getElementById(id);
    if (!element) return;
    element.classList.remove('summary-count-loaded');
    element.classList.add('summary-count-loading');
    element.setAttribute('aria-label', 'Loading');
    element.innerHTML = '<span class="summary-loading-balls" aria-hidden="true"><span></span><span></span><span></span></span>';
}

function setSummaryCountValue(id, value) {
    const element = document.getElementById(id);
    if (!element) return;
    element.textContent = value ?? 0;
    element.classList.remove('summary-count-loading');
    element.classList.add('summary-count-loaded');
    element.removeAttribute('aria-label');
}

function updateSummary(data) {
    const version = ++summaryRenderVersion;
    Object.entries(SUMMARY_IDS).forEach(([key, id], index) => {
        if (key === 'holiday' || key === 'teacher_leave') return;
        const element = document.getElementById(id);
        if (!element) return;
        window.setTimeout(() => {
            if (version !== summaryRenderVersion) return;
            setSummaryCountValue(id, data[key] ?? 0);
        }, index * 45);
    });
}

function setTableLoading() {
    if (!els.tbody) return;
    els.tbody.setAttribute('aria-busy', 'true');
    els.tbody.innerHTML = `
        <tr>
            <td colspan="11" class="table-loading-cell">
                <span class="table-loading-spinner" aria-hidden="true"></span>
                <span>Loading class logs...</span>
            </td>
        </tr>
    `;
}

// ── Data Fetching ─────────────────────────────────────────────────
async function fetchAndRender() {
    const requestVersion = ++tableRequestVersion;
    const summaryPromise = fetchSummary();
    setTableLoading();
    try {
        const params = new URLSearchParams({
            action: 'class_logs',
            page: state.page,
            page_size: state.pageSize
        });
        
        if (state.search) params.append('search', state.search);
        if (state.date) params.append('date', state.date);
        if (state.regionalAdminId) params.append('regional_admin_id', state.regionalAdminId);
        if (state.centerId) params.append('center_id', state.centerId);
        if (state.teacherId) params.append('teacher_id', state.teacherId);
        if (state.statusFilter) params.append('status', state.statusFilter);
        
        const url = getUrl('class-attendance-logs') + '?' + params.toString();
        const res = await fetch(url, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Failed to fetch');
        if (requestVersion !== tableRequestVersion) return;

        renderTable(data.results);
        updatePagination(data);
    } catch (e) {
        console.error('Fetch failed:', e);
        if (requestVersion === tableRequestVersion) {
            showToast('Failed to load class logs', 'error');
            renderError();
        }
    }
    await summaryPromise;
}

function renderTable(logs) {
    if (!els.tbody) return;
    els.tbody.setAttribute('aria-busy', 'false');
    
    if (!logs || logs.length === 0) {
        els.tbody.innerHTML = `
            <tr>
                <td colspan="11" class="empty-state">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
                        <path d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"></path>
                    </svg>
                    <p>No class logs found</p>
                </td>
            </tr>
        `;
        return;
    }
    
    els.tbody.innerHTML = logs.map((log, index) => {
        const rowNum = (state.page - 1) * state.pageSize + index + 1;
        const center = log.center || {};
        const classObj = log.class_obj || {};
        const statusInfo = log.status_info || {};
        const statusConfig = STATUS_CONFIG[statusInfo.key] || STATUS_CONFIG.unknown;
        
        // Format start time
        let startTimeHtml = '<span class="text-muted">—</span>';
        let endTimeHtml = '<span class="text-muted">—</span>';
        if (classObj.started_date) {
            const startTime = formatTimeOnly(classObj.started_date);
            const startDate = formatDateOnly(classObj.started_date);
            startTimeHtml = `<div class="datetime-stack">
                <span class="datetime-time">${startTime}</span>
                <span class="datetime-date">${startDate}</span>
            </div>`;
        }
        if (classObj.end_date) {
            const endTime = formatTimeOnly(classObj.end_date);
            const endDate = formatDateOnly(classObj.end_date);
            endTimeHtml = `<div class="datetime-stack">
                <span class="datetime-time" style="font-weight: 400; color: #6b7280;">${endTime}</span>
                <span class="datetime-date">${endDate}</span>
            </div>`;
        }
        
        // Teacher name (from center object)
        const teacherName = center.teacher_name || '—';
        
        // Center info with village/district
        const centerName = center.center_name || '—';
        const villageName = center.village_name || '';
        const districtName = center.district_name || '';
        const centerLocation = [villageName, districtName].filter(Boolean).join(', ') || '—';
        
        // Present/Absent links
        const classId = classObj.id || 0;
        const presentHtml = statusInfo.present > 0 ? 
            `<a href="#" class="count-link" style="color: #16a34a; font-weight: 500;" onclick="openStudentDetailModal(${classId}, 'present'); return false;">${statusInfo.present}</a>` : 
            '<span style="color: #16a34a; font-weight: 500;">0</span>';
        const absentHtml = statusInfo.absent > 0 ? 
            `<a href="#" class="count-link" style="color: #dc2626; font-weight: 500;" onclick="openStudentDetailModal(${classId}, 'absent'); return false;">${statusInfo.absent}</a>` : 
            '<span style="color: #dc2626; font-weight: 500;">0</span>';
        
        // Location link
        const centerId = center.id || 0;
        const lat = center.latitude || 0;
        const lng = center.longitude || 0;
        const locationHtml = centerId && centerName ? 
            `<a href="#" class="location-link" onclick="openLocationMap(${centerId}, '${escapeHtml(centerName)}', ${lat}, ${lng}); return false;">
                <svg class="location-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"></path><circle cx="12" cy="10" r="3"></circle></svg> View on Map
            </a>` : 
            '<span class="text-muted">—</span>';
        
        // Status badge
        let statusLabel = statusConfig.label;
        if (statusInfo.key === 'holiday' && statusInfo.tooltip) {
            statusLabel = statusInfo.tooltip.replace('Holiday: ', '');
        }
        
        // Gross hours
        const grossHoursHtml = statusInfo.gross_hours ? 
            `<span class="text-muted" style="font-size: 12px;">${statusInfo.gross_hours}h</span>` : 
            '<span class="text-muted">—</span>';
        
        const actionHtml = log.can_end ? `
            <button type="button" class="class-action-btn" data-class-id="${classId}" onclick="endClassFromLogs(${classId}, this)">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>
                End Class
            </button>
        ` : '<span class="class-action-empty">—</span>';

        return `
            <tr>
                <td class="text-center">${rowNum}</td>
                <td>${escapeHtml(teacherName)}</td>
                <td>${escapeHtml(centerName)}<br><span class="text-muted" style="font-size: 11px;">${escapeHtml(centerLocation)}</span></td>
                <td>${startTimeHtml}</td>
                <td>${endTimeHtml}</td>
                <td class="text-center hours-cell">${grossHoursHtml}</td>
                <td class="text-center">${presentHtml}</td>
                <td class="text-center">${absentHtml}</td>
                <td>${locationHtml}</td>
                <td>
                    <span class="status-badge ${statusConfig.className}">
                        <span class="status-icon" style="background: ${statusConfig.color};">${statusConfig.icon}</span>
                        <span class="status-text">${statusLabel}</span>
                    </span>
                </td>
                <td>
                    ${actionHtml}
                </td>
            </tr>
        `;
    }).join('');
    
}

window.endClassFromLogs = async function(classId, button) {
    if (!classId || !button || button.disabled) return;

    const confirmed = window.confirm(
        'End this class? Attendance is already marked and the class will be closed.'
    );
    if (!confirmed) return;

    const originalHtml = button.innerHTML;
    button.disabled = true;
    button.innerHTML = '<span class="spinner" style="width:14px;height:14px;border:2px solid currentColor;border-top-color:transparent;border-radius:50%;animation:spin 1s linear infinite;"></span> Ending...';

    try {
        const response = await fetch(
            getUrl('class-attendance-logs') + '?action=end_class',
            {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-Requested-With': 'XMLHttpRequest',
                    'X-CSRFToken': typeof getCsrfToken === 'function' ? getCsrfToken() : ''
                },
                credentials: 'same-origin',
                body: JSON.stringify({ class_id: classId })
            }
        );
        const data = await response.json();
        if (!response.ok) {
            throw new Error(data.detail || 'Failed to end class');
        }

        showToast(data.message || 'Class ended successfully', 'success');
        await fetchAndRender();
        if (state.date) fetchHolidayAndLeaveCounts(state.date);
    } catch (error) {
        console.error('End class failed:', error);
        showToast(error.message || 'Failed to end class', 'error');
        button.disabled = false;
        button.innerHTML = originalHtml;
    }
};

function updatePagination(data) {
    state.totalLogs = data.count || 0;
    state.totalPages = data.total_pages || 0;
    
    if (state.totalLogs > 0) {
        if (els.pagination) els.pagination.style.display = 'flex';
        if (els.start) els.start.textContent = data.page * state.pageSize - state.pageSize + 1;
        if (els.end) els.end.textContent = Math.min(data.page * state.pageSize, state.totalLogs);
        if (els.total) els.total.textContent = state.totalLogs;
        
        // Update prev/next buttons
        if (els.prevPage) els.prevPage.disabled = state.page <= 1;
        if (els.nextPage) els.nextPage.disabled = state.page >= state.totalPages;
        
        // Page numbers
        renderPageNumbers();
    } else {
        if (els.pagination) els.pagination.style.display = 'none';
    }
}

function renderPageNumbers() {
    if (!els.pageNumbers) return;
    
    let html = '';
    const maxPages = 5;
    let startPage = Math.max(1, state.page - Math.floor(maxPages / 2));
    let endPage = Math.min(state.totalPages, startPage + maxPages - 1);
    
    if (endPage - startPage + 1 < maxPages) {
        startPage = Math.max(1, endPage - maxPages + 1);
    }
    
    for (let i = startPage; i <= endPage; i++) {
        html += `<button class="btn btn-sm ${i === state.page ? 'btn-primary' : 'btn-secondary'}" data-page="${i}">${i}</button>`;
    }
    
    els.pageNumbers.innerHTML = html;
    
    els.pageNumbers.querySelectorAll('button').forEach(btn => {
        btn.addEventListener('click', () => {
            state.page = parseInt(btn.dataset.page);
            fetchAndRender();
        });
    });
}

function renderError() {
    if (!els.tbody) return;
    els.tbody.setAttribute('aria-busy', 'false');
    els.tbody.innerHTML = `
        <tr>
            <td colspan="11" class="empty-state" style="color: #dc2626;">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
                    <circle cx="12" cy="12" r="10"></circle>
                    <line x1="12" y1="8" x2="12" y2="12"></line>
                    <line x1="12" y1="16" x2="12.01" y2="16"></line>
                </svg>
                <p>Failed to load class logs</p>
            </td>
        </tr>
    `;
}

// ── Dropdown Loading ──────────────────────────────────────────────
async function loadRegionalAdminDropdown() {
    try {
        const res = await fetch(getUrl('regional-admin-dropdown-list'), {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        const data = await res.json();
        
        if (els.regionalAdminFilter && data.results) {
            els.regionalAdminFilter.innerHTML = '<option value="">All Regional Admins</option>' +
                data.results.map(ra => `<option value="${ra.id}">${escapeHtml(ra.name)}</option>`).join('');
        }
    } catch (e) {
        console.error('Failed to load regional admins:', e);
    }
}

async function loadCenterDropdown(regionalAdminId = '') {
    try {
        let url = getUrl('center-dropdown-list');
        if (regionalAdminId) {
            url += '?regional_admin_id=' + encodeURIComponent(regionalAdminId);
        }
        const res = await fetch(url, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        const data = await res.json();
        
        if (els.centerFilter && data.results) {
            els.centerFilter.innerHTML = '<option value="">All Centres</option>' +
                data.results.map(c => `<option value="${c.id}">${escapeHtml(c.name)}</option>`).join('');
        }
    } catch (e) {
        console.error('Failed to load centers:', e);
    }
}

async function loadTeacherDropdown(centerId = '') {
    try {
        let url = getUrl('teacher-dropdown-list');
        if (centerId) {
            url += '?center_id=' + encodeURIComponent(centerId);
        }
        const res = await fetch(url, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        const data = await res.json();
        
        if (els.teacherFilter && data.results) {
            els.teacherFilter.innerHTML = '<option value="">All Teachers</option>' +
                data.results.map(t => `<option value="${t.id}">${escapeHtml(t.name)}</option>`).join('');
        }
    } catch (e) {
        console.error('Failed to load teachers:', e);
    }
}

// ── Detail Modal ──────────────────────────────────────────────────
window.openStudentDetailModal = async function(classId, filterType) {
    showGlobalLoader();
    try {
        const params = new URLSearchParams({
            action: 'class_log_detail',
            class_id: classId,
            filter: filterType
        });
        
        const url = getUrl('class-attendance-logs') + '?' + params.toString();
        const res = await fetch(url, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Failed to fetch details');
        
        const modal = document.getElementById('student-detail-modal');
        const title = document.getElementById('student-detail-title');
        const body = document.getElementById('student-detail-body');
        
        title.textContent = `${filterType === 'present' ? 'Present' : 'Absent'} Students - ${data.class_name || 'Class'}`;
        
        if (!data.students || data.students.length === 0) {
            body.innerHTML = `
                <div class="empty-state">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
                        <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path>
                        <circle cx="9" cy="7" r="4"></circle>
                        <path d="M23 21v-2a4 4 0 0 0-3-3.87"></path>
                        <path d="M16 3.13a4 4 0 0 1 0 7.75"></path>
                    </svg>
                    <p>No ${filterType} students found</p>
                </div>
            `;
        } else {
            body.innerHTML = `
                <div class="table-wrapper" style="overflow-x: auto;">
                    <table class="table" style="min-width: 600px;">
                        <thead>
                            <tr>
                                <th style="width: 50px;">#</th>
                                <th>Student Name</th>
                                <th>Roll Number</th>
                                <th>Scan Time</th>
                                <th>Type</th>
                                <th>Location Verified</th>
                                <th>Coordinates</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${data.students.map((s, i) => `
                                <tr>
                                    <td class="text-center">${i + 1}</td>
                                    <td>${escapeHtml(s.name || '—')}</td>
                                    <td>${escapeHtml(s.roll_number || '—')}</td>
                                    <td>${escapeHtml(s.scan_time || '—')}</td>
                                    <td>
                                        <span class="status-badge ${s.type ? 'status-completed' : 'status-cancelled'}">
                                            ${s.type ? '✓ Present' : '✕ Absent'}
                                        </span>
                                    </td>
                                    <td class="text-center">
                                        ${s.location_verified ? 
                                            '<span style="color: #16a34a;">✓ Yes</span>' : 
                                            '<span style="color: #dc2626;">✕ No</span>'
                                        }
                                    </td>
                                    <td class="text-center">${escapeHtml(s.coordinates || '—')}</td>
                                </tr>
                            `).join('')}
                        </tbody>
                    </table>
                </div>
            `;
        }
        
        openModal(modal);
    } catch (e) {
        console.error('Detail fetch failed:', e);
        showToast('Failed to load student details', 'error');
    } finally {
        hideGlobalLoader();
    }
};

window.closeStudentDetailModal = function() {
    const modal = document.getElementById('student-detail-modal');
    closeModal(modal);
};

// ── Holiday & Teacher Leave Detail Functions ──────────────────────
async function fetchHolidayAndLeaveCounts(date) {
    if (!date) {
        setSummaryCountValue('count-holiday', 0);
        setSummaryCountValue('count-teacher-leave', 0);
        return;
    }

    setSummaryCountLoading('count-holiday');
    setSummaryCountLoading('count-teacher-leave');
    try {
        const holidaysRes = await fetch('/attendance/class-logs/?action=holidays_on_date&date=' + date, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        });
        const holidaysData = await holidaysRes.json();
        setSummaryCountValue('count-holiday', holidaysData.count || 0);

        const leavesRes = await fetch('/attendance/class-logs/?action=teacher_leaves_on_date&date=' + date, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        });
        const leavesData = await leavesRes.json();
        setSummaryCountValue('count-teacher-leave', leavesData.count || 0);
    } catch (e) {
        console.error('Failed to fetch holiday/leave counts:', e);
        setSummaryCountValue('count-holiday', 0);
        setSummaryCountValue('count-teacher-leave', 0);
    }
}

window.openHolidayDetailModal = async function() {
    const date = els.date ? els.date.value : '';
    if (!date) {
        showToast('Please select a date first', 'warning');
        return;
    }
    
    if (els.holidayDetailDate) els.holidayDetailDate.textContent = formatDateForDisplay(date);
    if (els.holidayDetailTbody) els.holidayDetailTbody.innerHTML = '<tr><td colspan="8" style="text-align:center; padding:20px;">Loading...</td></tr>';
    if (els.holidayDetailEmpty) els.holidayDetailEmpty.style.display = 'none';
    
    openModal(els.holidayDetailModal);
    
    try {
        const res = await fetch('/attendance/class-logs/?action=holidays_on_date&date=' + date + '&detail=1', {
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        });
        const data = await res.json();
        
        if (data.holidays && data.holidays.length > 0) {
            if (els.holidayDetailTbody) {
                els.holidayDetailTbody.innerHTML = data.holidays.map(h => 
                    '<tr>' +
                    '<td>' + escapeHtml(h.name) + '</td>' +
                    '<td>' + escapeHtml(h.description || '-') + '</td>' +
                    '<td><span class="badge badge-' + (h.type === 'academic' ? 'info' : 'warning') + '">' + (h.type === 'academic' ? 'Academic' : 'Center') + '</span></td>' +
                    '<td>' + escapeHtml(h.center_names ? h.center_names.join(', ') : (h.type === 'academic' ? 'All Centers' : '-')) + '</td>' +
                    '<td>' + h.start_date + '</td>' +
                    '<td>' + h.end_date + '</td>' +
                    '<td>' + escapeHtml(h.regional_admins ? h.regional_admins.join(', ') : '-') + '</td>' +
                    '<td>' + escapeHtml(h.teachers ? h.teachers.join(', ') : '-') + '</td>' +
                    '</tr>'
                ).join('');
            }
        } else {
            if (els.holidayDetailTbody) els.holidayDetailTbody.innerHTML = '';
            if (els.holidayDetailEmpty) els.holidayDetailEmpty.style.display = 'block';
        }
    } catch (e) {
        console.error('Failed to load holiday details:', e);
        if (els.holidayDetailTbody) els.holidayDetailTbody.innerHTML = '<tr><td colspan="8" style="text-align:center; padding:20px; color:#dc2626;">Failed to load</td></tr>';
    }
};

window.closeHolidayDetailModal = function() {
    closeModal(els.holidayDetailModal);
};

window.openTeacherLeaveDetailModal = async function() {
    const date = els.date ? els.date.value : '';
    if (!date) {
        showToast('Please select a date first', 'warning');
        return;
    }
    
    if (els.teacherLeaveDetailDate) els.teacherLeaveDetailDate.textContent = formatDateForDisplay(date);
    if (els.teacherLeaveDetailTbody) els.teacherLeaveDetailTbody.innerHTML = '<tr><td colspan="8" style="text-align:center; padding:20px;">Loading...</td></tr>';
    if (els.teacherLeaveDetailEmpty) els.teacherLeaveDetailEmpty.style.display = 'none';
    
    openModal(els.teacherLeaveDetailModal);
    
    try {
        const res = await fetch('/attendance/class-logs/?action=teacher_leaves_on_date&date=' + date + '&detail=1', {
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        });
        const data = await res.json();
        
        if (data.leaves && data.leaves.length > 0) {
            if (els.teacherLeaveDetailTbody) {
                els.teacherLeaveDetailTbody.innerHTML = data.leaves.map(l => 
                    '<tr>' +
                    '<td>' + escapeHtml(l.teacher_name) + '</td>' +
                    '<td>' + escapeHtml(l.center_name) + '</td>' +
                    '<td>' + escapeHtml(l.name) + '</td>' +
                    '<td>' + escapeHtml(l.description || '-') + '</td>' +
                    '<td>' + l.start_date + '</td>' +
                    '<td>' + l.end_date + '</td>' +
                    '<td><span class="badge ' + (LEAVE_STATUS_BADGES[Number(l.approval_status)] || 'badge-secondary') + '">' + (LEAVE_STATUS_LABELS[Number(l.approval_status)] || '-') + '</span></td>' +
                    '<td>' + (l.continuous_days || 0) + '</td>' +
                    '</tr>'
                ).join('');
            }
        } else {
            if (els.teacherLeaveDetailTbody) els.teacherLeaveDetailTbody.innerHTML = '';
            if (els.teacherLeaveDetailEmpty) els.teacherLeaveDetailEmpty.style.display = 'block';
        }
    } catch (e) {
        console.error('Failed to load teacher leave details:', e);
        if (els.teacherLeaveDetailTbody) els.teacherLeaveDetailTbody.innerHTML = '<tr><td colspan="8" style="text-align:center; padding:20px; color:#dc2626;">Failed to load</td></tr>';
    }
};

window.closeTeacherLeaveDetailModal = function() {
    closeModal(els.teacherLeaveDetailModal);
};

function formatDateForDisplay(dateStr) {
    if (!dateStr) return '';
    const [year, month, day] = dateStr.split('-');
    const date = new Date(year, month - 1, day);
    return date.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
}

function escapeHtml(text) {
    if (!text) return '-';
    return String(text)
        .replace(/&/g, '&')
        .replace(/</g, '<')
        .replace(/>/g, '>')
        .replace(/"/g, '"')
        .replace(/'/g, '&#039;');
}

// ── Location Map Modal ────────────────────────────────────────────
window.openLocationMap = function(centerId, centerName, latitude, longitude) {
    if (els.mapClassName) els.mapClassName.textContent = centerName;
    if (els.mapCenterInfo) els.mapCenterInfo.textContent = `Centre ID: ${centerId}`;
    if (els.mapCoordinates) els.mapCoordinates.textContent = `Lat: ${latitude}, Lng: ${longitude}`;
    
    openModal(els.mapModal);
    
    // Initialize map after modal is visible and Google Maps is loaded
    waitForMaps(() => {
        setTimeout(() => {
            initLocationMap(latitude, longitude);
        }, 100);
    });
};

function initLocationMap(lat, lng) {
    if (state.currentMap) return;
    
    const canvas = document.getElementById('map-modal-canvas');
    if (!canvas) return;
    
    try {
        if (typeof google === 'undefined' || !google.maps) {
            console.warn('Google Maps not loaded');
            canvas.innerHTML = '<div style="padding: 20px; text-align: center; color: #6b7280;">Google Maps not available</div>';
            return;
        }
        
        const center = { lat: parseFloat(lat), lng: parseFloat(lng) };
        
        state.currentMap = new google.maps.Map(canvas, {
            center: center,
            zoom: 15,
            mapTypeControl: false,
            streetViewControl: false,
            fullscreenControl: true
        });
        
        state.currentMapMarker = new google.maps.Marker({
            position: center,
            map: state.currentMap,
            title: 'Centre Location'
        });
        
        google.maps.event.addListenerOnce(state.currentMap, 'idle', () => {
            google.maps.event.trigger(state.currentMap, 'resize');
            state.currentMap.setCenter(center);
        });
        
    } catch (e) {
        console.error('Map init failed:', e);
        canvas.innerHTML = '<div style="padding: 20px; text-align: center; color: #dc2626;">Failed to load map</div>';
    }
}

// ── Export Function ──────────────────────────────────────────────
async function exportClassLogs() {
    const btn = document.getElementById('btn-export-logs');
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner" style="width:16px;height:16px;border:2px solid #fff;border-top-color:transparent;border-radius:50%;animation:spin 1s linear infinite;"></span> Exporting...';
    }
    
    // Snapshot the filters at click time so the export stays consistent
    // even if the user changes filters while the export is in flight.
    const snapshot = {
        search: state.search,
        date: state.date,
        regionalAdminId: state.regionalAdminId,
        centerId: state.centerId,
        teacherId: state.teacherId,
        statusFilter: state.statusFilter
    };
    
    try {
        await loadSheetJS();
        
        // Build common filter params from the snapshot
        const buildParams = (action) => {
            const params = new URLSearchParams({ action });
            if (snapshot.search) params.append('search', snapshot.search);
            if (snapshot.date) params.append('date', snapshot.date);
            if (snapshot.regionalAdminId) params.append('regional_admin_id', snapshot.regionalAdminId);
            if (snapshot.centerId) params.append('center_id', snapshot.centerId);
            if (snapshot.teacherId) params.append('teacher_id', snapshot.teacherId);
            if (snapshot.statusFilter) params.append('status', snapshot.statusFilter);
            return params;
        };
        
        // Fetch summary data (tiles/cards)
        const summaryParams = buildParams('class_log_summary');
        summaryParams.set('page_size', '1'); // summary doesn't need pagination
        const summaryRes = await fetch(getUrl('class-attendance-logs') + '?' + summaryParams.toString(), {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        const summaryData = await summaryRes.json();
        if (!summaryRes.ok) throw new Error(summaryData.detail || 'Failed to fetch summary');
        
        // Fetch detail table data
        const detailParams = buildParams('class_logs_export');
        const detailRes = await fetch(getUrl('class-attendance-logs') + '?' + detailParams.toString(), {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin'
        });
        const detailData = await detailRes.json();
        if (!detailRes.ok) throw new Error(detailData.detail || 'Failed to fetch detail data');
        
        if ((!detailData.results || detailData.results.length === 0) && !summaryData) {
            showToast('No data to export', 'warning');
            return;
        }
        
        const filterDate = snapshot.date || new Date().toISOString().split('T')[0];
        
        // ==========================================
        // SHEET 1: Summary Tiles (the cards at top)
        // ==========================================
        const summaryWsData = [];
        summaryWsData.push(['Class Attendance Logs - Summary Tiles Export']);
        summaryWsData.push(['Date:', filterDate]);
        summaryWsData.push(['Generated:', new Date().toLocaleString()]);
        summaryWsData.push([]);
        
        // Summary headers
        const summaryHeaders = ['Tile', 'Count', 'Description'];
        summaryWsData.push(summaryHeaders);
        
        // Define tile order and descriptions matching the UI
        const tileDefinitions = [
            { key: 'total', label: 'Total', desc: 'Total centres' },
            { key: 'in_progress', label: 'In Progress', desc: 'Classes currently in progress' },
            { key: 'active_ended', label: 'Ended (Not Closed)', desc: 'Classes ended but not closed by teacher' },
            { key: 'active_ended_no_att', label: 'Not Ended (No Attendance)', desc: 'Classes not ended, no attendance taken' },
            { key: 'completed', label: 'Completed', desc: 'Classes completed with attendance' },
            { key: 'completed_no_attendance', label: 'Completed (No Attendance)', desc: 'Classes completed but no attendance marked' },
            { key: 'cancelled', label: 'Cancelled', desc: 'Classes cancelled' },
            { key: 'holiday', label: 'Holiday', desc: 'Centres with holiday' },
            { key: 'teacher_leave', label: 'Teacher Leave', desc: 'Centres with teacher on leave' },
            { key: 'not_started', label: 'Not Started', desc: 'Classes not yet started' },
            { key: 'no_class', label: 'Class Not Held', desc: 'No class scheduled for this date' },
            { key: 'total_students', label: 'Total Students', desc: 'Total enrolled students across centres' },
            { key: 'total_students_in_class', label: 'Total Students In Class', desc: 'Students present in class sessions' },
            { key: 'total_present', label: 'Total Present', desc: 'Total present students' },
            { key: 'total_absent', label: 'Total Absent', desc: 'Total absent students' }
        ];
        
        tileDefinitions.forEach(tile => {
            const count = summaryData[tile.key] || 0;
            summaryWsData.push([tile.label, count, tile.desc]);
        });
        
        const summaryWb = XLSX.utils.book_new();
        const summaryWs = XLSX.utils.aoa_to_sheet(summaryWsData);
        
        // Style summary sheet
        summaryWs['!cols'] = [
            { wch: 35 }, // Tile
            { wch: 12 }, // Count
            { wch: 45 }  // Description
        ];
        
        // Style metadata rows
        for (let r = 0; r <= 2; r++) {
            const cellRef = XLSX.utils.encode_cell({ r, c: 0 });
            if (summaryWs[cellRef]) {
                summaryWs[cellRef].s = {
                    font: { bold: true, sz: 12, color: { rgb: '1F2937' } },
                    fill: { fgColor: { rgb: 'F3F4F6' } }
                };
            }
        }
        
        // Style header row (row 4)
        for (let c = 0; c < summaryHeaders.length; c++) {
            const cellRef = XLSX.utils.encode_cell({ r: 4, c });
            if (summaryWs[cellRef]) {
                summaryWs[cellRef].s = {
                    font: { bold: true, sz: 11, color: { rgb: 'FFFFFF' } },
                    fill: { fgColor: { rgb: '2563EB' } },
                    alignment: { horizontal: 'center', vertical: 'center', wrapText: true },
                    border: {
                        top: { style: 'thin', color: { rgb: '1E40AF' } },
                        bottom: { style: 'thin', color: { rgb: '1E40AF' } },
                        left: { style: 'thin', color: { rgb: '1E40AF' } },
                        right: { style: 'thin', color: { rgb: '1E40AF' } }
                    }
                };
            }
        }
        
        // Style data rows with tile-specific colors
        tileDefinitions.forEach((tile, idx) => {
            const r = 5 + idx; // data starts at row 5
            const isEven = idx % 2 === 0;
            const bgColor = isEven ? 'FFFFFF' : 'F9FAFB';
            
            for (let c = 0; c < summaryHeaders.length; c++) {
                const cellRef = XLSX.utils.encode_cell({ r, c });
                if (summaryWs[cellRef]) {
                    summaryWs[cellRef].s = {
                        font: { sz: 10, color: { rgb: '1F2937' } },
                        fill: { fgColor: { rgb: bgColor } },
                        alignment: { horizontal: c === 1 ? 'center' : 'left', vertical: 'center', wrapText: true },
                        border: {
                            top: { style: 'thin', color: { rgb: 'E5E7EB' } },
                            bottom: { style: 'thin', color: { rgb: 'E5E7EB' } },
                            left: { style: 'thin', color: { rgb: 'E5E7EB' } },
                            right: { style: 'thin', color: { rgb: 'E5E7EB' } }
                        }
                    };
                }
            }
            
            // Color the count cell based on tile type
            const countCellRef = XLSX.utils.encode_cell({ r, c: 1 });
            if (summaryWs[countCellRef]) {
                let countColor = '1F2937';
                if (['completed', 'total_present'].includes(tile.key)) countColor = '16A34A';
                else if (['cancelled', 'total_absent'].includes(tile.key)) countColor = 'DC2626';
                else if (['in_progress', 'active_ended', 'active_ended_no_att'].includes(tile.key)) countColor = '3B82F6';
                else if (['completed_no_attendance', 'holiday', 'teacher_leave'].includes(tile.key)) countColor = 'F59E0B';
                else if (['not_started', 'no_class'].includes(tile.key)) countColor = '6B7280';
                
                summaryWs[countCellRef].s = {
                    ...summaryWs[countCellRef].s,
                    font: { bold: true, sz: 12, color: { rgb: countColor } }
                };
            }
        });
        
        summaryWs['!freeze'] = { xSplit: 0, ySplit: 5, topLeftCell: 'A6' };
        XLSX.utils.book_append_sheet(summaryWb, summaryWs, 'Summary Tiles');
        
        // ==========================================
        // SHEET 2: Detail Table Data
        // ==========================================
        if (detailData.results && detailData.results.length > 0) {
            const detailWsData = [];
            detailWsData.push(['Class Attendance Logs - Detail Export']);
            detailWsData.push(['Date:', filterDate]);
            detailWsData.push(['Generated:', new Date().toLocaleString()]);
            detailWsData.push(['Total Records:', detailData.results.length]);
            detailWsData.push([]);
            
            const detailHeaders = [
                'S.No.',
                'Teacher',
                'Centre',
                'Village',
                'District',
                'Start Time',
                'End Time',
                'Gross Hours',
                'Present',
                'Absent',
                'Location',
                'Status'
            ];
            detailWsData.push(detailHeaders);
            
            detailData.results.forEach((log, index) => {
                const center = log.center || {};
                const classObj = log.class_obj || {};
                const statusInfo = log.status_info || {};
                const statusConfig = STATUS_CONFIG[statusInfo.key] || STATUS_CONFIG.unknown;
                
                let startTime = '—';
                let endTime = '—';
                if (classObj.started_date) {
                    const date = new Date(classObj.started_date);
                    startTime = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true }) + ' ' + date.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: '2-digit' });
                }
                if (classObj.end_date) {
                    const date = new Date(classObj.end_date);
                    endTime = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true }) + ' ' + date.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: '2-digit' });
                }
                
                const teacherName = center.teacher_name || '—';
                const centerName = center.center_name || '—';
                const villageName = center.village_name || '—';
                const districtName = center.district_name || '—';
                const grossHours = statusInfo.gross_hours ? statusInfo.gross_hours + 'h' : '—';
                const present = statusInfo.present || 0;
                const absent = statusInfo.absent || 0;
                const location = (center.latitude && center.longitude) ? 'Has Coordinates' : 'No Coordinates';
                const statusLabel = statusConfig.label;
                
                detailWsData.push([
                    index + 1,
                    teacherName,
                    centerName,
                    villageName,
                    districtName,
                    startTime,
                    endTime,
                    grossHours,
                    present,
                    absent,
                    location,
                    statusLabel
                ]);
            });
            
            const detailWs = XLSX.utils.aoa_to_sheet(detailWsData);
            detailWs['!cols'] = [
                { wch: 8 }, { wch: 20 }, { wch: 25 }, { wch: 20 }, { wch: 20 },
                { wch: 22 }, { wch: 22 }, { wch: 12 }, { wch: 10 }, { wch: 10 },
                { wch: 18 }, { wch: 25 }
            ];
            
            const headerRow = 5;
            const dataStartRow = headerRow + 1;
            const dataEndRow = dataStartRow + detailData.results.length - 1;
            
            // Style metadata rows
            for (let r = 0; r <= 3; r++) {
                const cellRef = XLSX.utils.encode_cell({ r, c: 0 });
                if (detailWs[cellRef]) {
                    detailWs[cellRef].s = {
                        font: { bold: true, sz: 12, color: { rgb: '1F2937' } },
                        fill: { fgColor: { rgb: 'F3F4F6' } }
                    };
                }
            }
            
            // Style header row
            for (let c = 0; c < detailHeaders.length; c++) {
                const cellRef = XLSX.utils.encode_cell({ r: headerRow, c });
                if (detailWs[cellRef]) {
                    detailWs[cellRef].s = {
                        font: { bold: true, sz: 11, color: { rgb: 'FFFFFF' } },
                        fill: { fgColor: { rgb: '2563EB' } },
                        alignment: { horizontal: 'center', vertical: 'center', wrapText: true },
                        border: {
                            top: { style: 'thin', color: { rgb: '1E40AF' } },
                            bottom: { style: 'thin', color: { rgb: '1E40AF' } },
                            left: { style: 'thin', color: { rgb: '1E40AF' } },
                            right: { style: 'thin', color: { rgb: '1E40AF' } }
                        }
                    };
                }
            }
            
            // Style data rows
            for (let r = dataStartRow; r <= dataEndRow; r++) {
                const isEven = (r - dataStartRow) % 2 === 0;
                const bgColor = isEven ? 'FFFFFF' : 'F9FAFB';
                
                for (let c = 0; c < detailHeaders.length; c++) {
                    const cellRef = XLSX.utils.encode_cell({ r, c });
                    if (detailWs[cellRef]) {
                        detailWs[cellRef].s = {
                            font: { sz: 10, color: { rgb: '1F2937' } },
                            fill: { fgColor: { rgb: bgColor } },
                            alignment: { horizontal: c === 0 || (c >= 8 && c <= 9) ? 'center' : 'left', vertical: 'center', wrapText: true },
                            border: {
                                top: { style: 'thin', color: { rgb: 'E5E7EB' } },
                                bottom: { style: 'thin', color: { rgb: 'E5E7EB' } },
                                left: { style: 'thin', color: { rgb: 'E5E7EB' } },
                                right: { style: 'thin', color: { rgb: 'E5E7EB' } }
                            }
                        };
                    }
                }
                
                // Color status column
                const log = detailData.results[r - dataStartRow];
                const statusInfo = log.status_info || {};
                const statusConfig = STATUS_CONFIG[statusInfo.key] || STATUS_CONFIG.unknown;
                const statusColor = statusConfig.color.replace('#', '').toUpperCase();
                
                const statusCellRef = XLSX.utils.encode_cell({ r, c: detailHeaders.length - 1 });
                if (detailWs[statusCellRef]) {
                    detailWs[statusCellRef].s = {
                        ...detailWs[statusCellRef].s,
                        font: { bold: true, sz: 10, color: { rgb: statusColor } },
                        fill: { fgColor: { rgb: bgColor } },
                        alignment: { horizontal: 'center', vertical: 'center', wrapText: true },
                        border: {
                            top: { style: 'thin', color: { rgb: 'E5E7EB' } },
                            bottom: { style: 'thin', color: { rgb: 'E5E7EB' } },
                            left: { style: 'thin', color: { rgb: 'E5E7EB' } },
                            right: { style: 'thin', color: { rgb: 'E5E7EB' } }
                        }
                    };
                }
            }
            
            detailWs['!freeze'] = { xSplit: 0, ySplit: headerRow + 1, topLeftCell: 'A' + (headerRow + 2) };
            XLSX.utils.book_append_sheet(summaryWb, detailWs, 'Detail Logs');
        }
        
        // Generate filename and download
        const filename = `Class_Attendance_Logs_${filterDate.replace(/-/g, '')}_${new Date().toISOString().slice(0, 10).replace(/-/g, '')}.xlsx`;
        XLSX.writeFile(summaryWb, filename);
        
        const totalSheets = detailData.results && detailData.results.length > 0 ? '2 sheets (Summary Tiles + Detail Logs)' : '1 sheet (Summary Tiles)';
        showToast(`Exported ${totalSheets} successfully`, 'success');
    } catch (e) {
        console.error('Export failed:', e);
        showToast('Export failed: ' + e.message, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg><span>Export</span>';
        }
    }
}

// Expose closeModal globally for modal-backdrop close buttons
window.closeModal = closeModal;