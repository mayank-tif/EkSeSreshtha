"""Common helpers for the web app (esswebapp).

Shared business logic for the web application, kept separate from the
APIS app helpers so each can evolve independently.

Current helpers:
    - save_center_web: create/update Center with assignment sync
      (optional lat/lng, ORM-based, session auth)
    - Activity logging for web app admin actions (shared ActivityLog table)
      Generates human-readable messages like:
      - "New student Amit Kumar registered"
      - "Teacher Mahesh Prasad added to the system"
      - "Centre Urban Learning Hub was created"
"""
import json
import logging
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from django.db import transaction, models
from APIS.models import Center, Teacher, RegionalAdmin, CenterAssignUser, Student, StudentAttendance, User, ActivityLog, ClassActivityLog, ClassModel, Holidays, RegionalAdminPanchayat, RegionalAdminVidhanSabha
from django.db.models import Count

logger = logging.getLogger(__name__)


def _get_web_user_id(request):
    """Get current user id from the web session (set by LoginRequiredMixin)."""
    web_user = getattr(request, 'web_user', None) or {}
    return web_user.get('user_id')


def get_client_ip(request):
    """Get client IP address from request"""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        ip = x_forwarded_for.split(',')[0].strip()
    else:
        ip = request.META.get('REMOTE_ADDR')
    return ip


def log_web_activity(request, action, module, record_id=None, record_name=None, data=None):
    """
    Log user activity to ActivityLog model (shared by API and web app)
    Generates human-readable messages for the activity feed.
    
    Args:
        request: HTTP request object
        action: Action performed (e.g., 'CREATE', 'UPDATE', 'DELETE', 'LOGIN', 'LOGOUT', 'ACTIVATE', 'DEACTIVATE')
        module: Module name (e.g., 'Student', 'Teacher', 'Centre', 'District', 'VidhanSabha', 'Panchayat', 'Village', 'Auth')
        record_id: Optional ID of the affected record
        record_name: Optional name of the affected record (for display)
        data: Optional additional data as dict
    """
    try:
        user_data = request.session.get('user')
        user_id = user_data.get('user_id') if user_data else None
        user_name = user_data.get('name') if user_data else None
        role = user_data.get('role_code') if user_data else None
        
        # Generate human-readable message
        message = _generate_activity_message(action, module, record_name, user_name, data)
        
        # Runs in its own savepoint: if this INSERT fails while the caller is
        # inside transaction.atomic(), the connection would otherwise be marked
        # for rollback and the caller's NEXT query would raise Django's
        # "An error occurred in the current transaction..." - hiding the real error.
        with transaction.atomic():
            ActivityLog.objects.create(
                user_id=user_id,
                user_name=user_name,
                role=role,
                action=action,
                module=module,
                record_id=record_id,
                record_name=record_name,
                message=message,
                data=json.dumps(data) if data else None,
                ip_address=get_client_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', '')[:500]
            )
    except Exception as e:
        logger.exception(f'Failed to log activity: {e}')


def _generate_activity_message(action, module, record_name, user_name=None, data=None):
    """Generate human-readable activity message."""
    if not record_name:
        record_name = 'record'
    
    module_display = {
        'Student': 'student',
        'Teacher': 'teacher',
        'Centre': 'centre',
        'District': 'district',
        'VidhanSabha': 'vidhan sabha',
        'Panchayat': 'panchayat',
        'Village': 'village',
        'Auth': '',
    }.get(module, module.lower())
    
    action_messages = {
        'CREATE': {
            'Student': f'New student {record_name} registered',
            'Teacher': f'Teacher {record_name} added to the system',
            'Centre': f'Centre {record_name} was created',
            'District': f'District {record_name} was created',
            'VidhanSabha': f'Vidhan Sabha {record_name} was created',
            'Panchayat': f'Panchayat {record_name} was created',
            'Village': f'Village {record_name} was created',
        },
        'UPDATE': {
            'Student': f'Student {record_name} was updated',
            'Teacher': f'Teacher {record_name} was updated',
            'Centre': f'Centre {record_name} was updated',
            'District': f'District {record_name} was updated',
            'VidhanSabha': f'Vidhan Sabha {record_name} was updated',
            'Panchayat': f'Panchayat {record_name} was updated',
            'Village': f'Village {record_name} was updated',
        },
        'DELETE': {
            'Student': f'Student {record_name} was removed',
            'Teacher': f'Teacher {record_name} was removed',
            'Centre': f'Centre {record_name} was removed',
            'District': f'District {record_name} was removed',
            'VidhanSabha': f'Vidhan Sabha {record_name} was removed',
            'Panchayat': f'Panchayat {record_name} was removed',
            'Village': f'Village {record_name} was removed',
        },
        'ACTIVATE': {
            'Student': f'Student {record_name} was activated',
            'Teacher': f'Teacher {record_name} was activated',
            'Centre': f'Centre {record_name} was activated',
        },
        'DEACTIVATE': {
            'Student': f'Student {record_name} was deactivated',
            'Teacher': f'Teacher {record_name} was deactivated',
            'Centre': f'Centre {record_name} was deactivated',
        },
        'LOGIN': {
            'Auth': f'{user_name or "User"} logged in',
        },
        'LOGOUT': {
            'Auth': f'{user_name or "User"} logged out',
        },
    }
    
    # Get user_name from session for LOGIN/LOGOUT
    # This is a fallback - ideally we'd pass it in
    try:
        from django.http import HttpRequest
        # Can't access request here directly, so use generic message
        pass
    except:
        pass
    
    if action in action_messages and module in action_messages[action]:
        return action_messages[action][module]
    
    # Generic fallback
    action_lower = action.lower()
    if action_lower in ['create', 'update', 'delete', 'activate', 'deactivate']:
        return f'{module_display} {record_name} was {action_lower}d'
    return f'{action} {module_display} {record_name}'


def save_center_web(center_data, request):
    """Create or update a Center for the web app.

    Args:
        center_data: dict with PascalCase keys (matches APIS helper contract):
            Id (0 = create, >0 = update), CenterName, Address, DistrictId,
            VidhanSabhaId, PanchayatId, VillageId, Latitude, Longitude,
            AssignedTeachers, AssignedRegionalAdmin, StartedDate, ClassStatus
        request: Django request with request.web_user session dict.

    Returns:
        The saved Center ORM instance, or None if update target not found.
    """
    logger.info("WebCenterHelper : SaveCenter : Started")

    center_id = int(center_data.get('Id', 0) or 0)
    current_user_id = _get_web_user_id(request)

    with transaction.atomic():
        if center_id > 0:
            center = _update_center(center_id, center_data, current_user_id)
            if center is None:
                return None
        else:
            center = _create_center(center_data, current_user_id)

    return center


def _update_center(center_id, center_data, current_user_id):
    """Update an existing center. Preserves Status and ClassStatus."""
    try:
        center = Center.objects.get(id=center_id, status=True)
    except Center.DoesNotExist:
        logger.error(f"WebCenterHelper : Center not found with ID: {center_id}")
        return None
    
    old_teacher_id = center.assigned_teachers
    old_regional_admin_id = center.assigned_regional_admin

    # Update scalar fields only when provided
    if center_data.get('CenterName') is not None:
        center.center_name = center_data['CenterName']
    if center_data.get('Address') is not None:
        center.address = center_data['Address']
    # Key presence means "apply" (explicit None unassigns);
    # absent key preserves the current assignee.
    if 'AssignedTeachers' in center_data:
        center.assigned_teachers = center_data['AssignedTeachers']
    if 'AssignedRegionalAdmin' in center_data:
        center.assigned_regional_admin = center_data['AssignedRegionalAdmin']
    if center_data.get('StartedDate') is not None:
        center.started_date = center_data['StartedDate']
    if center_data.get('VidhanSabhaId') is not None:
        center.vidhan_sabha_id = center_data['VidhanSabhaId']
    if center_data.get('DistrictId') is not None:
        center.district_id = center_data['DistrictId']
    if center_data.get('PanchayatId') is not None:
        center.panchayat_id = center_data['PanchayatId']
    if center_data.get('VillageId') is not None:
        center.village_id = center_data['VillageId']

    # Latitude/longitude are OPTIONAL for the web app.
    # Handle three cases:
    # 1. Both provided and non-empty -> update lat/long, set VERIFIED, update verified_at/by
    # 2. Both explicitly provided but empty/falsy -> clear lat/long, set PENDING, preserve verified_at/by
    # 3. Not provided -> preserve existing location data/status
    latitude = center_data.get('Latitude')
    longitude = center_data.get('Longitude')
    lat_provided = 'Latitude' in center_data
    lng_provided = 'Longitude' in center_data
    
    if lat_provided and lng_provided:
        # Both explicitly provided in request
        lat_empty = latitude is None or latitude == ''
        lng_empty = longitude is None or longitude == ''
        
        if lat_empty and lng_empty:
            # User cleared both lat/long - set to PENDING, clear coordinates
            center.latitude = None
            center.longitude = None
            center.location_status = 'PENDING'
            # DO NOT change location_verified_at and location_verified_by
        elif not lat_empty and not lng_empty:
            # Both have valid values - update coordinates and set VERIFIED
            center.latitude = Decimal(str(latitude))
            center.longitude = Decimal(str(longitude))
            center.location_status = 'VERIFIED'
            center.location_verified_at = datetime.now()
            center.location_verified_by_id = current_user_id
        # If one is empty and other is not, don't change anything (invalid state)

    center.updated_on = datetime.now()
    center.updated_by = current_user_id
    # Handle Status field (activate/deactivate centre)
    if 'Status' in center_data:
        center.status = center_data['Status']
    center.save()

    # Sync teacher / regional-admin assignment statuses when changed
    if old_teacher_id != center.assigned_teachers:
        _unassign_old_teacher(old_teacher_id, center_id, current_user_id)
        _assign_new_teacher(center, current_user_id)

    if old_regional_admin_id != center.assigned_regional_admin:
        _unassign_old_regional_admin(old_regional_admin_id, center_id, current_user_id)
        _assign_new_regional_admin(center, current_user_id)

    return center


def _create_center(center_data, current_user_id):
    """Create a new center."""
    latitude = center_data.get('Latitude')
    longitude = center_data.get('Longitude')
    has_location = latitude is not None and longitude is not None

    teacher_user_id = center_data.get('AssignedTeachers')
    regional_admin_user_id = center_data.get('AssignedRegionalAdmin')

    center = Center(
        center_guid_id=str(uuid.uuid4()),
        center_name=center_data.get('CenterName'),
        assigned_teachers=teacher_user_id,
        assigned_regional_admin=regional_admin_user_id,
        started_date=center_data.get('StartedDate'),
        vidhan_sabha_id=center_data.get('VidhanSabhaId'),
        district_id=center_data.get('DistrictId'),
        panchayat_id=center_data.get('PanchayatId'),
        village_id=center_data.get('VillageId'),
        status=True,
        class_status=center_data.get('ClassStatus', False),
        created_date=datetime.now(),
        created_on=datetime.now(),
        created_by=current_user_id,
        latitude=Decimal(str(latitude)) if has_location else None,
        longitude=Decimal(str(longitude)) if has_location else None,
        location_status="VERIFIED" if has_location else "PENDING",
        location_verified_at=datetime.now() if has_location else None,
        location_verified_by_id=current_user_id if has_location else None,
        address=center_data.get('Address')
    )
    center.save()

    if teacher_user_id:
        _assign_new_teacher(center, current_user_id)
    if regional_admin_user_id:
        _assign_new_regional_admin(center, current_user_id)

    return center


# ── Assignment helpers ────────────────────────────────────────────

def _unassign_old_teacher(old_teacher_id, center_id, current_user_id):
    """Clear assignment flags on the previously assigned teacher (if no other center) and deactivate CenterAssignUser."""
    if not old_teacher_id:
        return
    try:
        old_teacher = Teacher.objects.filter(user_id=old_teacher_id, status=True).first()
        if old_teacher:
            other_center = Center.objects.filter(
                assigned_teachers=old_teacher_id,
                status=True
            ).exclude(id=center_id).first()
            if not other_center:
                old_teacher.assigned_teacher_status = False
                old_teacher.updated_on = datetime.now()
                old_teacher.updated_by = current_user_id
                old_teacher.center = None
                old_teacher.save()
        
        # Deactivate old CenterAssignUser entries for this teacher (type=3)
        CenterAssignUser.objects.filter(
            users_id=old_teacher_id,
            center_id=center_id,
            type=3,
            status=True
        ).update(
            status=False,
            updated_by=current_user_id,
            updated_on=datetime.now()
        )
    except Exception as e:
        logger.error(f"WebCenterHelper : Error updating old teacher status: {str(e)}")


def _assign_new_teacher(center, current_user_id):
    """Set assignment flags on the newly assigned teacher and log history."""
    if not center.assigned_teachers:
        return
    try:
        new_teacher = Teacher.objects.filter(user_id=center.assigned_teachers, status=True).first()
        if new_teacher:
            new_teacher.assigned_teacher_status = True
            new_teacher.updated_on = datetime.now()
            new_teacher.updated_by = current_user_id
            new_teacher.center = center
            new_teacher.save()

            if new_teacher.user:
                # Deactivate any existing active CenterAssignUser for this teacher (type=3) across ALL centers
                CenterAssignUser.objects.filter(
                    users_id=new_teacher.user.id,
                    type=3,
                    status=True
                ).update(
                    status=False,
                    updated_by=current_user_id,
                    updated_on=datetime.now()
                )
                
                # Create new CenterAssignUser entry for this teacher-center assignment (type=3)
                CenterAssignUser.objects.create(
                    center_id=center.id,
                    users_id=new_teacher.user.id,
                    type=3,
                    date=datetime.now(),
                    status=True,
                    created_by=current_user_id,
                    created_on=datetime.now()
                )
    except Exception as e:
        logger.error(f"WebCenterHelper : Error updating new teacher status: {str(e)}")


def _unassign_old_regional_admin(old_regional_admin_id, center_id, current_user_id):
    """Clear assignment flags on the previously assigned regional admin (if no other center) and deactivate CenterAssignUser."""
    if not old_regional_admin_id:
        return
    try:
        old_ra = RegionalAdmin.objects.filter(user_id=old_regional_admin_id, status=True).first()
        if old_ra:
            other_center = Center.objects.filter(
                assigned_regional_admin=old_regional_admin_id,
                status=True
            ).exclude(id=center_id).first()
            if not other_center:
                old_ra.assigned_regional_admin_status = False
                old_ra.updated_on = datetime.now()
                old_ra.updated_by = current_user_id
                old_ra.save()
        
        # Deactivate old CenterAssignUser entries for this regional admin (type=2)
        CenterAssignUser.objects.filter(
            users_id=old_regional_admin_id,
            center_id=center_id,
            type=2,
            status=True
        ).update(
            status=False,
            updated_by=current_user_id,
            updated_on=datetime.now()
        )
    except Exception as e:
        logger.error(f"WebCenterHelper : Error updating old regional admin status: {str(e)}")


def _assign_new_regional_admin(center, current_user_id):
    """Set assignment flags on the newly assigned regional admin and log history."""
    if not center.assigned_regional_admin:
        return
    try:
        new_ra = RegionalAdmin.objects.filter(user_id=center.assigned_regional_admin, status=True).first()
        if new_ra:
            new_ra.assigned_regional_admin_status = True
            new_ra.updated_on = datetime.now()
            new_ra.updated_by = current_user_id
            new_ra.save()

            if new_ra.user:
                # Deactivate any existing active CenterAssignUser for this regional admin (type=2) across ALL centers
                CenterAssignUser.objects.filter(
                    users_id=new_ra.user.id,
                    type=2,
                    status=True
                ).update(
                    status=False,
                    updated_by=current_user_id,
                    updated_on=datetime.now()
                )
                
                # Create new CenterAssignUser entry for this regional admin-center assignment (type=2)
                CenterAssignUser.objects.create(
                    center_id=center.id,
                    users_id=new_ra.user.id,
                    type=2,
                    date=datetime.now(),
                    status=True,
                    created_by=current_user_id,
                    created_on=datetime.now()
                )
    except Exception as e:
        logger.error(f"WebCenterHelper : Error updating new regional admin status: {str(e)}")


# ==================================================================
# RBAC HELPERS - Role-Based Access Control
# ==================================================================

def get_user_assigned_center_ids(user_id):
    """
    Get center IDs assigned to a user (via CenterAssignUser).
    Used for Regional Admin to filter data by their centers.
    
    Args:
        user_id: User ID
    
    Returns:
        List of center IDs
    """
    if not user_id:
        return []
    
    print("get_user_assigned_center_ids", user_id)  # --- IGNORE ---
    
    center_ids = list(CenterAssignUser.objects.filter(
        users_id=user_id,
        status=True
    ).values_list('center_id', flat=True))
    print("center_ids", center_ids)  # --- IGNORE ---
    
    return center_ids


def get_user_accessible_center_ids(request):
    """
    Get center IDs accessible by the current user based on role.
    Super Admin: All centers
    Regional Admin: Only assigned centers
    
    Args:
        request: Django request object
    
    Returns:
        List of center IDs or None (None means all centers)
    """
    user_data = request.session.get('user')
    if not user_data:
        return []
    
    role_code = user_data.get('role_code')
    user_id = user_data.get('user_id')
    
    if role_code == 'SUPER_ADMIN':
        return None  # None means all centers
    
    if role_code == 'REGIONAL_ADMIN':
        return get_user_assigned_center_ids(user_id)
    
    return []  # Default: no access


def get_regional_admin_assignments(user_id):
    """
    Get location assignments for a Regional Admin directly from RegionalAdmin model.
    Returns dict with district_ids, vidhan_sabha_ids, panchayat_ids, village_ids.
    Returns None for Super Admin (meaning all).
    """
    try:
        ra = RegionalAdmin.objects.filter(user_id=user_id, status=True).first()
        if not ra:
            return {'district_ids': [], 'vidhan_sabha_ids': [], 'panchayat_ids': [], 'village_ids': []}

        # Source of truth for panchayats AND vidhan sabhas are the assignment tables
        # (an RA can cover many of each). The legacy single FKs are removed.
        panchayat_ids = list(
            RegionalAdminPanchayat.objects
            .filter(regional_admin=ra, status=True, panchayat__isnull=False)
            .values_list('panchayat_id', flat=True)
            .distinct()
        )
        vidhan_sabha_ids = list(
            RegionalAdminVidhanSabha.objects
            .filter(regional_admin=ra, status=True, vidhan_sabha__isnull=False)
            .values_list('vidhan_sabha_id', flat=True)
            .distinct()
        )
        return {
            'district_ids': [ra.district_id] if ra.district_id else [],
            'vidhan_sabha_ids': vidhan_sabha_ids,
            'panchayat_ids': panchayat_ids,
            'village_ids': [ra.village_id] if ra.village_id else [],
        }
    except Exception:
        return {'district_ids': [], 'vidhan_sabha_ids': [], 'panchayat_ids': [], 'village_ids': []}


def get_user_accessible_district_ids(request):
    """Get district IDs accessible by the current user."""
    user_data = request.session.get('user')
    if not user_data:
        return []
    
    role_code = user_data.get('role_code')
    user_id = user_data.get('user_id')
    
    if role_code == 'SUPER_ADMIN':
        return None  # All districts
    
    if role_code == 'REGIONAL_ADMIN':
        assignments = get_regional_admin_assignments(user_id)
        return assignments['district_ids']
    
    return []


def get_user_accessible_vidhan_sabha_ids(request):
    """Get vidhan sabha IDs accessible by the current user."""
    user_data = request.session.get('user')
    if not user_data:
        return []
    
    role_code = user_data.get('role_code')
    user_id = user_data.get('user_id')
    
    if role_code == 'SUPER_ADMIN':
        return None
    
    if role_code == 'REGIONAL_ADMIN':
        assignments = get_regional_admin_assignments(user_id)
        return assignments['vidhan_sabha_ids']
    
    return []


def get_user_accessible_panchayat_ids(request):
    """Get panchayat IDs accessible by the current user."""
    user_data = request.session.get('user')
    if not user_data:
        return []
    
    role_code = user_data.get('role_code')
    user_id = user_data.get('user_id')
    
    if role_code == 'SUPER_ADMIN':
        return None
    
    if role_code == 'REGIONAL_ADMIN':
        assignments = get_regional_admin_assignments(user_id)
        return assignments['panchayat_ids']
    
    return []


def get_user_accessible_village_ids(request):
    """Get village IDs accessible by the current user."""
    user_data = request.session.get('user')
    if not user_data:
        return []
    
    role_code = user_data.get('role_code')
    user_id = user_data.get('user_id')
    
    if role_code == 'SUPER_ADMIN':
        return None
    
    if role_code == 'REGIONAL_ADMIN':
        assignments = get_regional_admin_assignments(user_id)
        return assignments['village_ids']
    
    return []


def can_access_module(request, module_name):
    """
    Check if user can access a specific module.
    
    Args:
        request: Django request object
        module_name: Module to check (e.g., 'centres', 'students', 'teachers', 'attendance', 'constituency', 'users')
    
    Returns:
        bool: True if access allowed
    """
    user_data = request.session.get('user')
    if not user_data:
        return False
    
    role_code = user_data.get('role_code')
    
    # Super admin has access to everything
    if role_code == 'SUPER_ADMIN':
        return True
    
    # Regional admin module permissions
    regional_admin_modules = {
        'dashboard': True,
        'centres': True,        # Can view/edit assigned centers
        'students': True,       # Can view/add/edit students in assigned centers
        'teachers': True,       # Can view teachers in assigned centers
        'attendance': True,     # Can view attendance for assigned centers
        'constituency': False,  # NO access
        'users': False,         # NO access
    }
    
    return regional_admin_modules.get(module_name, False)


def filter_queryset_by_user_centers(queryset, request, center_field='center_id'):
    """
    Filter a queryset by user's accessible centers.
    
    Args:
        queryset: Django queryset
        request: Django request object
        center_field: Field name for center relation (default: 'center_id')
    
    Returns:
        Filtered queryset
    """
    center_ids = get_user_accessible_center_ids(request)
    
    if center_ids is None:
        # Super admin - no filtering
        return queryset
    
    if not center_ids:
        # No accessible centers - return empty
        return queryset.none()
    
    # Filter by center_ids
    filter_kwargs = {f'{center_field}__in': center_ids}
    return queryset.filter(**filter_kwargs)


def get_user_accessible_centers_queryset(request, include_inactive=False):
    """
    Get Center queryset filtered by user's accessible centers.
    
    Args:
        request: Django request object
        include_inactive: If True, include centers with status=False (inactive)
    
    Returns:
        Filtered Center queryset
    """
    if include_inactive:
        return filter_queryset_by_user_centers(Center.objects.all(), request, 'id')
    return filter_queryset_by_user_centers(Center.objects.filter(status=True), request, 'id')


def get_user_accessible_students_queryset(request, include_inactive=False):
    """
    Get Student queryset filtered by user's accessible centers.
    
    Args:
        request: Django request object
        include_inactive: If True, include students with status=False (inactive)
    
    Returns:
        Filtered Student queryset
    """
    if include_inactive:
        return filter_queryset_by_user_centers(Student.objects.all(), request, 'center_id')
    return filter_queryset_by_user_centers(Student.objects.filter(status=True), request, 'center_id')


def get_user_accessible_teachers_queryset(request):
    """
    Get Teacher queryset filtered by user's accessible centers.
    Used for dashboard/stats where Teacher objects are needed.
    
    Args:
        request: Django request object
    
    Returns:
        Filtered Teacher queryset
    """
    center_ids = get_user_accessible_center_ids(request)
    print("get_user_accessible_teachers_queryset center_ids", center_ids)  # --- IGNORE ---
    
    if center_ids is None:
        print("get_user_accessible_teachers_queryset: Super Admin - returning all teachers")  # --- IGNORE ---
        return Teacher.objects.filter(status=True)
    
    if not center_ids:
        print("get_user_accessible_teachers_queryset: No accessible centers - returning empty queryset")  # --- IGNORE ---
        return Teacher.objects.none()
    
    # Teachers are linked to centers via center field
    return Teacher.objects.filter(center_id__in=center_ids, status=True)


def get_user_accessible_teachers_user_queryset(request):
    """
    Get User queryset for teachers filtered by user's accessible centers.
    Used for API endpoints where User objects with Teacher profiles are needed.
    
    Args:
        request: Django request object
    
    Returns:
        Filtered User queryset (with role and teacher select_related)
    """
    center_ids = get_user_accessible_center_ids(request)
    
    if center_ids is None:
        # Super Admin - all teachers
        return User.objects.filter(role__role_code='TEACHER', status=True)
    
    if not center_ids:
        # No accessible centers - empty queryset
        return User.objects.none()
    
    # Regional Admin - filter users who have Teacher profile with center in accessible centers
    return User.objects.filter(
        role__role_code='TEACHER',
        status=True,
        teacher__center_id__in=center_ids,
        teacher__status=True
    )


# CENTER ATTENDANCE HELPERS
# ==================================================================

def get_center_attendance_data(center_ids, attendance_date=None, start_date=None, end_date=None):
    """
    Get attendance data for a list of centers.
    
    Uses StudentAttendance records (created by API attendance marking)
    rather than ClassModel records.
    
    If start_date and end_date are provided, calculates average attendance
    percentage over the date range.
    Otherwise, uses attendance_date (defaults to today) for single-day attendance.
    
    Args:
        center_ids: List of center IDs
        attendance_date: date object or None (defaults to today) - used for single day
        start_date: date object or str (YYYY-MM-DD) - start of date range for average
        end_date: date object or str (YYYY-MM-DD) - end of date range for average
    
    Returns:
        dict mapping center_id -> {
            'total_students': int (active students in center),
            'present_students': int (present count for single day or average present per day),
            'attendance_pct': int (percentage),
            'teacher_name': str or None,
            'regional_admin_name': str or None,
        }
    """
    logger.info(f"WebCenterAttendanceHelper : GetCenterAttendanceData : Started for {len(center_ids)} centers, date={attendance_date}, start={start_date}, end={end_date}")
    
    if not center_ids:
        return {}
    
    # Parse dates
    def parse_date(d):
        if d is None:
            return None
        if isinstance(d, str):
            try:
                return datetime.strptime(d, '%Y-%m-%d').date()
            except ValueError:
                return None
        return d
    
    attendance_date = parse_date(attendance_date) or datetime.now().date()
    start_date = parse_date(start_date)
    end_date = parse_date(end_date) or datetime.now().date()
    
    # If date range is provided, use it for average attendance
    use_date_range = start_date is not None
    
    # 1. Get total enrolled students per center (all students assigned to center, regardless of status)
    student_counts = dict(
        Student.objects.filter(center_id__in=center_ids, status=True)
        .values('center_id').annotate(cnt=Count('id'))
        .values_list('center_id', 'cnt')
    )
    
    # 2. Get present student counts
    present_counts = {}
    
    if use_date_range:
        # Calculate average attendance over the date range
        # Get all working days (exclude holidays) in the date range
        # For each center, get attendance for each day and average it
        
        # Get holidays in date range for each center
        from django.db.models import Q
        
        # Academic holidays (apply to all centers)
        academic_holidays = set()
        holiday_qs = Holidays.objects.filter(
            status=True,
            academic_holiday=True,
            start_date__date__lte=end_date,
            end_date__date__gte=start_date
        ).values_list('start_date__date', 'end_date__date')
        for h_start, h_end in holiday_qs:
            current = h_start
            while current <= h_end:
                academic_holidays.add(current)
                current += timedelta(days=1)
        
        # Center-specific holidays
        center_holidays = {}
        holiday_center_qs = Holidays.objects.filter(
            status=True,
            academic_holiday=False,
            holiday_centers__center_id__in=center_ids,
            holiday_centers__status=True,
            start_date__date__lte=end_date,
            end_date__date__gte=start_date
        ).values_list('id', 'start_date__date', 'end_date__date', 'holiday_centers__center_id')
        for h_id, h_start, h_end, c_id in holiday_center_qs:
            if c_id not in center_holidays:
                center_holidays[c_id] = set()
            current = h_start
            while current <= h_end:
                center_holidays[c_id].add(current)
                current += timedelta(days=1)
        
        # Get all attendance records in date range for these centers
        attendance_qs = StudentAttendance.objects.filter(
            center_id__in=center_ids,
            scan_date__date__gte=start_date,
            scan_date__date__lte=end_date,
            status=True
        ).values('center_id', 'student_id', 'scan_date__date').distinct()
        
        # Filter to only count students actually enrolled in each center
        enrolled_ids_by_center = {}
        students = Student.objects.filter(center_id__in=center_ids, status=True).values('id', 'center_id')
        for s in students:
            enrolled_ids_by_center.setdefault(s['center_id'], set()).add(s['id'])
        
        # Count present days per student per center
        from collections import defaultdict
        student_present_days = defaultdict(lambda: defaultdict(set))  # center_id -> student_id -> set of dates
        
        for r in attendance_qs:
            c_id = r['center_id']
            stu_id = r['student_id']
            scan_date = r['scan_date__date']
            if c_id in enrolled_ids_by_center and stu_id in enrolled_ids_by_center[c_id]:
                student_present_days[c_id][stu_id].add(scan_date)
        
        # Calculate average attendance percentage for each center
        # Working days = total days in range - holidays (academic + center-specific)
        from datetime import timedelta
        total_days_in_range = (end_date - start_date).days + 1
        
        for center_id in center_ids:
            # Calculate working days for this center
            working_days = total_days_in_range - len(academic_holidays)
            if center_id in center_holidays:
                working_days -= len(center_holidays[center_id])
            working_days = max(working_days, 1)  # Avoid division by zero
            
            # Average present students per working day
            total_present = sum(len(dates) for dates in student_present_days[center_id].values())
            avg_present = total_present / working_days if working_days > 0 else 0
            present_counts[center_id] = avg_present
    else:
        # Single day attendance (existing logic)
        present_records = StudentAttendance.objects.filter(
            center_id__in=center_ids,
            scan_date__date=attendance_date,
            status=True,
        ).values('center_id', 'student_id').distinct()
        
        # Filter to only count students actually enrolled in each center
        enrolled_ids_by_center = {}
        students = Student.objects.filter(center_id__in=center_ids, status=True).values('id', 'center_id')
        for s in students:
            enrolled_ids_by_center.setdefault(s['center_id'], set()).add(s['id'])
        
        for r in present_records:
            c_id = r['center_id']
            stu_id = r['student_id']
            if c_id in enrolled_ids_by_center and stu_id in enrolled_ids_by_center[c_id]:
                present_counts[c_id] = present_counts.get(c_id, 0) + 1
    
    # 3. Get teacher and regional admin names in bulk
    user_ids = []
    centers = Center.objects.filter(id__in=center_ids, status=True).select_related()
    for c in centers:
        if c.assigned_teachers:
            user_ids.append(c.assigned_teachers)
        if c.assigned_regional_admin:
            user_ids.append(c.assigned_regional_admin)
    
    name_map = {}
    if user_ids:
        name_map = dict(User.objects.filter(id__in=set(user_ids), status=True).values_list('id', 'name'))
    
    # 4. Build result
    result = {}
    for center_id in center_ids:
        total = student_counts.get(center_id, 0)
        present = present_counts.get(center_id, 0)
        pct = int((present / total * 100)) if total > 0 else 0
        
        center = Center.objects.filter(id=center_id, status=True).first()
        teacher_name = None
        regional_admin_name = None
        if center:
            teacher_name = name_map.get(center.assigned_teachers)
            regional_admin_name = name_map.get(center.assigned_regional_admin)
        
        result[center_id] = {
            'total_students': total,
            'present_students': present,
            'attendance_pct': pct,
            'teacher_name': teacher_name,
            'regional_admin_name': regional_admin_name,
        }
    
    logger.info(f"WebCenterAttendanceHelper : GetCenterAttendanceData : End - {len(result)} centers")
    return result


def get_center_students_attendance(center_id, attendance_date=None):
    """
    Get all students for a center with their attendance status on a specific date.
    
    Args:
        center_id: Center ID
        attendance_date: date object or None (defaults to today)
    
    Returns:
        dict with:
            'center_id': center_id,
            'center_name': center_name,
            'attendance_date': date,
            'class_held': bool (whether class was conducted on this date),
            'class_cancelled': bool (whether class was cancelled on this date),
            'no_class_reason': str (reason: 'not_started', 'cancelled', or None),
            'students': list of {
                'id': student_id,
                'name': student_name,
                'enrollment_number': enrollment_number,
                'status': 'Present' | 'Absent' | 'No Class',
                'attendance_time': time or None
            }
    """
    logger.info(f"WebCenterAttendanceHelper : GetCenterStudentsAttendance : Started for center={center_id}, date={attendance_date}")
    
    if attendance_date is None:
        attendance_date = datetime.now().date()
    elif isinstance(attendance_date, str):
        try:
            attendance_date = datetime.strptime(attendance_date, '%Y-%m-%d').date()
        except ValueError:
            attendance_date = datetime.now().date()
    
    # Get all active students for this center
    students = Student.objects.filter(center_id=center_id, status=True).select_related().order_by('full_name')
    
    # Check if ANY attendance records exist for this center on this date
    # (present or absent records indicate class was conducted)
    any_attendance = StudentAttendance.objects.filter(
        center_id=center_id,
        scan_date__date=attendance_date,
        status=True
    ).exists()
    
    # Check for holiday on this date
    # Holidays don't have center_id directly - they use HolidayCenter junction table
    # Academic holidays (academic_holiday=True) apply to ALL centers
    # Center-specific holidays (academic_holiday=False) are linked via HolidayCenter
    holiday = Holidays.objects.filter(
        status=True,
        start_date__date__lte=attendance_date,
        end_date__date__gte=attendance_date
    ).filter(
        models.Q(academic_holiday=True) |
        models.Q(academic_holiday=False, holiday_centers__center_id=center_id, holiday_centers__status=True)
    ).distinct().first()
    
    is_holiday = False
    holiday_name = None
    if holiday:
        is_holiday = True
        holiday_name = holiday.name
    
    # Check class status for this center on this date
    # Find the active class for this center
    active_class = ClassModel.objects.filter(
        center_id=center_id,
        active_status=True
    ).exclude(status=3).first()  # exclude cancelled classes
    
    class_cancelled = False
    no_class_reason = None
    
    if active_class:
        class_start_date = active_class.started_date.date() if active_class.started_date else None
        if class_start_date and attendance_date < class_start_date:
            # Class hasn't started yet
            class_held = False
            no_class_reason = 'not_started'
        else:
            class_held = True
            # Check if there's a cancelled class on this specific date
            cancelled_class = ClassModel.objects.filter(
                center_id=center_id,
                status=3,  # cancelled
                cancel_date__date=attendance_date,
                active_status=True
            ).exists()
            if cancelled_class:
                class_cancelled = True
                no_class_reason = 'cancelled'
                class_held = False
    else:
        # No active class found for this center
        class_held = False
        no_class_reason = 'not_started'
    
    # Also check if there's any attendance records (overrides class schedule)
    if any_attendance:
        class_held = True
        class_cancelled = False
        no_class_reason = None
        is_holiday = False  # attendance overrides holiday
        holiday_name = None
    
    # Holiday takes precedence over class schedule (if no attendance)
    if is_holiday and not any_attendance:
        class_held = False
        class_cancelled = False
        no_class_reason = 'holiday'
    
    # Get present student IDs for this center on this date
    present_records = StudentAttendance.objects.filter(
        center_id=center_id,
        scan_date__date=attendance_date,
        status=True,
    ).values('student_id', 'scan_date').distinct()
    
    # Build attendance map
    attendance_map = {}
    for r in present_records:
        attendance_map[r['student_id']] = r['scan_date'].time() if hasattr(r['scan_date'], 'time') else None
    
    # Get center name
    center = Center.objects.filter(id=center_id, status=True).first()
    center_name = center.center_name if center else ''
    
    # Build result
    result = {
        'center_id': center_id,
        'center_name': center_name,
        'attendance_date': attendance_date,
        'class_held': class_held,
        'class_cancelled': class_cancelled,
        'is_holiday': is_holiday,
        'holiday_name': holiday_name,
        'no_class_reason': no_class_reason,
        'students': []
    }
    
    for student in students:
        present_time = attendance_map.get(student.id)
        if present_time:
            status = 'Present'
        elif class_held:
            status = 'Absent'
        else:
            status = 'No Class'
        
        result['students'].append({
            'id': student.id,
            'name': student.full_name,
            'enrollment_number': student.enrollment_id,
            'status': status,
            'attendance_time': present_time.isoformat() if present_time else None
        })
    
    logger.info(f"WebCenterAttendanceHelper : GetCenterStudentsAttendance : End - {len(result['students'])} students, class_held={class_held}, class_cancelled={class_cancelled}, reason={no_class_reason}")
    return result


def get_center_monthly_attendance(center_ids, year, month):
    """
    Get monthly attendance summary for centers using single query.
    
    Args:
        center_ids: List of center IDs
        year: Year (e.g., 2026)
        month: Month (1-12)
    
    Returns:
        dict mapping center_id -> {
            'total_students': int (enrolled students),
            'present_students': int (distinct students present at least once in month),
            'attendance_pct': int (percentage),
            'working_days': int (Mon-Sat in month up to today),
            'teacher_name': str,
            'regional_admin_name': str,
        }
    """
    from calendar import monthrange
    from datetime import datetime
    
    logger.info(f"WebCenterAttendanceHelper : GetCenterMonthlyAttendance : Started for {len(center_ids)} centers, {year}-{month}")
    
    if not center_ids:
        return {}
    
    start_date = datetime(year, month, 1).date()
    days_in_month = monthrange(year, month)[1]
    end_date = datetime(year, month, days_in_month).date()
    today = datetime.now().date()
    if end_date > today:
        end_date = today
    
    # Count working days (Mon-Sat) in the period
    working_days = 0
    current = start_date
    while current <= end_date:
        if current.weekday() < 6:  # Mon-Sat
            working_days += 1
        current += timedelta(days=1)
    
    # 1. Get total enrolled students per center
    student_counts = dict(
        Student.objects.filter(center_id__in=center_ids, status=True)
        .values('center_id').annotate(cnt=Count('id'))
        .values_list('center_id', 'cnt')
    )
    print("student_counts", student_counts)  # --- IGNORE ---
    
    # 2. Get daily present student counts per center (sum of daily present students)
    daily_present = StudentAttendance.objects.filter(
        center_id__in=center_ids,
        scan_date__date__gte=start_date,
        scan_date__date__lte=end_date,
        status=True,
    ).values('center_id', 'scan_date__date').annotate(
        daily_present=Count('student_id', distinct=True)
    )
    print("daily_present", list(daily_present))  # --- IGNORE ---
    # Filter to only count students actually enrolled in each center
    enrolled_ids_by_center = {}
    students = Student.objects.filter(center_id__in=center_ids, status=True).values('id', 'center_id')
    for s in students:
        enrolled_ids_by_center.setdefault(s['center_id'], set()).add(s['id'])
    
    # Sum up daily present counts per center
    present_counts = {}
    for r in daily_present:
        c_id = r['center_id']
        # We need to verify students are enrolled - but since we filter by center_id in query,
        # and attendance records already have center_id, they should be enrolled
        present_counts[c_id] = present_counts.get(c_id, 0) + r['daily_present']
    
    # 3. Get teacher and regional admin names
    user_ids = []
    centers = Center.objects.filter(id__in=center_ids, status=True).select_related()
    for c in centers:
        if c.assigned_teachers:
            user_ids.append(c.assigned_teachers)
        if c.assigned_regional_admin:
            user_ids.append(c.assigned_regional_admin)
    
    name_map = {}
    if user_ids:
        name_map = dict(User.objects.filter(id__in=set(user_ids), status=True).values_list('id', 'name'))
    
    # 4. Build result
    result = {}
    for center_id in center_ids:
        total = student_counts.get(center_id, 0)
        present = present_counts.get(center_id, 0)
        # Percentage = total student-days present / (total students * working_days) * 100
        max_possible = total * working_days
        pct = int((present / max_possible * 100)) if max_possible > 0 else 0
        
        center = Center.objects.filter(id=center_id, status=True).first()
        teacher_name = name_map.get(center.assigned_teachers) if center else None
        regional_admin_name = name_map.get(center.assigned_regional_admin) if center else None
        
        result[center_id] = {
            'total_students': total,
            'present_students': present,
            'attendance_pct': min(pct, 100),
            'working_days': working_days,
            'teacher_name': teacher_name,
            'regional_admin_name': regional_admin_name,
        }
    
    logger.info(f"WebCenterAttendanceHelper : GetCenterMonthlyAttendance : End - {len(result)} centers")
    return result


# ==================================================================
# STUDENT ATTENDANCE HISTORY HELPERS
# ==================================================================

def get_student_attendance_history(student_id, start_date=None, end_date=None):
    """
    Get attendance history for a specific student.
    
    Args:
        student_id: Student ID
        start_date: date object or None (defaults to 30 days ago)
        end_date: date object or None (defaults to today)
    
    Returns:
        List of dicts with 'date' and 'status' (Present/Absent)
    """
    logger.info(f"WebStudentAttendanceHelper : GetStudentAttendanceHistory : Started for student={student_id}")
    
    if start_date is None:
        start_date = datetime.now().date() - timedelta(days=30)
    elif isinstance(start_date, str):
        try:
            start_date = datetime.strptime(start_date, '%Y-%m-%d').date()
        except ValueError:
            start_date = datetime.now().date() - timedelta(days=30)
    
    if end_date is None:
        end_date = datetime.now().date()
    elif isinstance(end_date, str):
        try:
            end_date = datetime.strptime(end_date, '%Y-%m-%d').date()
        except ValueError:
            end_date = datetime.now().date()
    
    # Get attendance records for this student in the date range
    records = StudentAttendance.objects.filter(
        student_id=student_id,
        scan_date__date__gte=start_date,
        scan_date__date__lte=end_date,
        status=True
    ).values('scan_date', 'type').order_by('scan_date')
    
    # Group by date - if multiple records for same day, consider Present if any is Present
    attendance_by_date = {}
    for record in records:
        date_key = record['scan_date'].date()
        if date_key not in attendance_by_date:
            attendance_by_date[date_key] = 'Absent'
        if record['type'] is True or record['type'] == 'True':  # Present
            attendance_by_date[date_key] = 'Present'
    
    # Convert to list format
    result = []
    for date_key, status in sorted(attendance_by_date.items()):
        result.append({
            'date': date_key,
            'status': status
        })
    
    logger.info(f"WebStudentAttendanceHelper : GetStudentAttendanceHistory : End - {len(result)} records")
    return result


def get_student_monthly_attendance(student_id, year, month):
    """
    Get attendance summary for a specific student for a given month.
    
    Args:
        student_id: Student ID
        year: Year (e.g., 2026)
        month: Month (1-12)
    
    Returns:
        dict with 'present', 'absent', 'total_days', 'working_days', 'percentage'
    """
    from calendar import monthrange
    
    start_date = datetime(year, month, 1).date()
    days_in_month = monthrange(year, month)[1]
    end_date = datetime(year, month, days_in_month).date()
    today = datetime.now().date()
    if end_date > today:
        end_date = today
    
    # Only days on which a class was actually conducted count (no-class days are NOT absent)
    center_id = Student.objects.filter(id=student_id, status=True).values_list('center_id', flat=True).first()
    class_dates = set()
    if center_id:
        session_rows = ClassModel.objects.filter(
            center_id=center_id,
            started_date__date__gte=start_date,
            started_date__date__lte=end_date,
            active_status=True
        ).exclude(status=3).values_list('started_date', flat=True)  # status 3 = cancelled
        class_dates = {d.date() if hasattr(d, 'date') else d for d in session_rows}
    working_days = sum(1 for d in class_dates if start_date <= d <= end_date)
    
    history = get_student_attendance_history(student_id, start_date, end_date)
    
    present = sum(1 for r in history if r['status'] == 'Present')
    absent = max(working_days - present, 0)
    total_recorded = present + absent
    
    # Percentage based on working days, not just recorded days
    pct = int((present / working_days * 100)) if working_days > 0 else 0
    
    return {
        'present': present,
        'absent': absent,
        'total_days': total_recorded,
        'working_days': working_days,
        'percentage': min(pct, 100)
    }


def get_student_daily_attendance(student_id, year, month):
    """
    Get day-wise attendance for a specific student for a given month.
    
    Args:
        student_id: Student ID
        year: Year (e.g., 2026)
        month: Month (1-12)
    
    Returns:
        List of dicts with 'day' and 'status' for each day in the month
    """
    from calendar import monthrange
    
    days_in_month = monthrange(year, month)[1]
    today = datetime.now().date()
    
    history = get_student_attendance_history(student_id,
        datetime(year, month, 1).date(),
        datetime(year, month, days_in_month).date()
    )
    
    # Build lookup
    attendance_map = {r['date']: r['status'] for r in history}
    
    # Dates on which a class was actually conducted at this student's center.
    # Days without a class session are shown as 'No Class' (NOT Absent).
    # Absent applies ONLY when a class was conducted and the student has no Present record.
    center_id = Student.objects.filter(id=student_id, status=True).values_list('center_id', flat=True).first()
    class_dates = set()
    if center_id:
        session_rows = ClassModel.objects.filter(
            center_id=center_id,
            started_date__date__gte=datetime(year, month, 1).date(),
            started_date__date__lte=datetime(year, month, days_in_month).date(),
            active_status=True
        ).exclude(status=3).values_list('started_date', flat=True)  # status 3 = cancelled
        class_dates = {d.date() if hasattr(d, 'date') else d for d in session_rows}
    
    result = []
    for day in range(1, days_in_month + 1):
        date = datetime(year, month, day).date()
        if date > today:
            continue  # Skip future dates
        if date.weekday() == 6:  # Skip Sundays
            continue
        
        if date in attendance_map:
            status = attendance_map[date]              # recorded (class present/absent or manual)
        elif date in class_dates:
            status = 'Absent'                          # class was held, student not present
        else:
            status = 'No Class'                        # no class conducted that day
        
        result.append({
            'day': day,
            'date': date,
            'status': status
        })
    
    return result


# ============================================================
# Class Activity Report Helpers
# ============================================================

def get_class_activity_logs_queryset(request, filters=None):
    """
    Build queryset for ClassActivityLog with filters and access control.
    Used by both list API and export API.
    
    Args:
        request: HTTP request object
        filters: dict with optional keys:
            - start_date (str): YYYY-MM-DD
            - end_date (str): YYYY-MM-DD
            - center_id (str/int): center ID
            - teacher_id (str/int): teacher/user ID
            - action_type (str): CLASS_STARTED, ATTENDANCE_MARKED, CLASS_ENDED
            - status (str): SUCCESS, FAILED
            - search (str): search text
    
    Returns:
        queryset: Filtered ClassActivityLog queryset
    """
    
    if filters is None:
        filters = {}
    
    # Get user accessible centers
    accessible_center_ids = get_user_accessible_center_ids(request)
    
    # Build queryset
    queryset = ClassActivityLog.objects.all()
    
    # Filter by accessible centers
    if accessible_center_ids is not None:
        queryset = queryset.filter(center_id__in=accessible_center_ids)
    
    
    # Date range filter
    start_date = filters.get('start_date')
    end_date = filters.get('end_date')
    
    if start_date:
        try:
            start_dt = datetime.strptime(start_date, '%Y-%m-%d')
            queryset = queryset.filter(created_on__gte=start_dt)
        except ValueError:
            pass
    if end_date:
        try:
            end_dt = datetime.strptime(end_date, '%Y-%m-%d') + timedelta(days=1)
            queryset = queryset.filter(created_on__lt=end_dt)
        except ValueError:
            pass
    
    # Center filter
    center_id = filters.get('center_id')
    if center_id:
        queryset = queryset.filter(center_id=center_id)
    
    # Teacher/User filter
    teacher_id = filters.get('teacher_id')
    if teacher_id:
        queryset = queryset.filter(user_id=teacher_id)
    
    # Action type filter
    action_type = filters.get('action_type')
    if action_type:
        queryset = queryset.filter(action=action_type)
    
    # Status filter
    status_filter = filters.get('status')
    if status_filter:
        queryset = queryset.filter(status=status_filter)
    
    # Search filter
    search = filters.get('search', '').strip()
    if search:
        queryset = queryset.filter(
            Q(center_name__icontains=search) |
            Q(user_name__icontains=search) |
            Q(class_name__icontains=search) |
            Q(user_mobile__icontains=search) |
            Q(reason__icontains=search)
        )
    
    # Order by newest first
    queryset = queryset.order_by('-created_on')
    
    return queryset


def get_class_activity_logs_data(request, filters=None, page=None, page_size=None):
    """
    Get paginated class activity logs data.
    Used by list API.
    
    Args:
        request: HTTP request object
        filters: dict of filter parameters
        page: page number (1-indexed)
        page_size: items per page
    
    Returns:
        dict: {results: [], pagination: {}}
    """
    from APIS.models import ClassActivityLog
    
    queryset = get_class_activity_logs_queryset(request, filters)
    
    if page is not None and page_size is not None:
        total_count = queryset.count()
        total_pages = (total_count + page_size - 1) // page_size
        
        start_idx = (page - 1) * page_size
        end_idx = start_idx + page_size
        
        logs = queryset[start_idx:end_idx]
    else:
        logs = queryset
        total_count = queryset.count()
        total_pages = 1
    
    results = []
    for log in logs:
        results.append({
            'id': log.id,
            'created_on': log.created_on.isoformat() if log.created_on else None,
            'action': log.action,
            'action_display': dict(ClassActivityLog.ACTION_CHOICES).get(log.action, log.action),
            'user_id': log.user_id,
            'user_name': log.user_name,
            'user_mobile': log.user_mobile,
            'user_role': log.user_role,
            'user_latitude': str(log.user_latitude) if log.user_latitude else None,
            'user_longitude': str(log.user_longitude) if log.user_longitude else None,
            'center_id': log.center_id,
            'center_name': log.center_name,
            'center_latitude': str(log.center_latitude) if log.center_latitude else None,
            'center_longitude': str(log.center_longitude) if log.center_longitude else None,
            'class_id': log.class_id,
            'class_name': log.class_name,
            'status': log.status,
            'reason': log.reason,
            'attendance_count': log.attendance_count,
            'ip_address': log.ip_address,
        })
    
    return {
        'results': results,
        'pagination': {
            'page': page or 1,
            'page_size': page_size or total_count,
            'total_count': total_count,
            'total_pages': total_pages,
            'has_next': (page or 1) < total_pages,
            'has_prev': (page or 1) > 1
        }
    }