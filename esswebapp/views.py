from django.conf import settings
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.files.storage import default_storage
from django.core.mail import EmailMessage
from django.shortcuts import render, redirect
from django.test import RequestFactory
from django.views import View
from django.http import JsonResponse
from django.db import models, transaction
from django.db.models import Prefetch, Count, Q
from django.db.models.functions import ExtractYear
from django.core.files.base import ContentFile

import json
import uuid
import logging
from datetime import date, datetime, timedelta, timezone
from APIS.helper import *


# IST timezone offset (+05:30)
IST = timezone(timedelta(hours=5, minutes=30))

def to_ist_isoformat(dt):
    """Convert naive datetime (assumed to be IST) to ISO format with IST timezone offset"""
    if dt is None:
        return None
    # If already timezone-aware, convert to IST
    if dt.tzinfo is not None:
        dt = dt.astimezone(IST)
    else:
        # Assume naive datetime is in IST
        dt = dt.replace(tzinfo=IST)
    return dt.isoformat()

from APIS.models import *
from APIS.utils import (hash_password, generate_ra_enrolment_roll_id,
                        generate_student_roll_number, generate_student_enrollment_id)
from .helpers import *
from .forms import LoginForm
import base64
from EkSeSreshtha.env_details import (
    GOOGLE_MAPS_API_KEY,
    DAILY_CLASS_REPORT_SCHEDULE_LOGGER_NAME,
    DAILY_CLASS_REPORT_TO_EMAILS,
    DAILY_CLASS_REPORT_CC_EMAILS,
)
from calendar import monthrange


logger = logging.getLogger(__name__)


# Allowed role codes for web login
ALLOWED_WEB_ROLES = ['SUPER_ADMIN', 'REGIONAL_ADMIN']

PAGE_SIZE = 50


def get_user_json(user_data):
    """Convert user data dict to JSON string safe for HTML attribute"""
    if not user_data:
        return '{}'
    return json.dumps(user_data)


class LoginRequiredMixin:
    """Mixin to require login for class-based views"""
    def dispatch(self, request, *args, **kwargs):
        user_data = request.session.get('user')
        if not user_data:
            # For AJAX requests, return 401 instead of redirect
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'detail': 'Authentication required'}, status=401)
            return redirect('esswebapp:login')
        
        role_code = user_data.get('role_code')
        if role_code not in ['SUPER_ADMIN', 'REGIONAL_ADMIN']:
            request.session.flush()
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'detail': 'Unauthorized'}, status=401)
            return redirect('esswebapp:login')
        
        # Attach user data to request
        request.web_user = user_data
        return super().dispatch(request, *args, **kwargs)


class PermissionRequiredMixin:
    """Mixin to check module-level permissions for Regional Admin"""
    required_module = None  # Override in subclass: 'centres', 'students', etc.
    required_role = None    # Override in subclass: 'SUPER_ADMIN' to restrict to super admin only
    
    def dispatch(self, request, *args, **kwargs):
        # First check login
        user_data = request.session.get('user')
        if not user_data:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'detail': 'Authentication required'}, status=401)
            return redirect('esswebapp:login')
        
        role_code = user_data.get('role_code')
        if role_code not in ['SUPER_ADMIN', 'REGIONAL_ADMIN']:
            request.session.flush()
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'detail': 'Unauthorized'}, status=401)
            return redirect('esswebapp:login')
        
        # Check role restriction (SUPER_ADMIN only)
        if self.required_role == 'SUPER_ADMIN' and role_code != 'SUPER_ADMIN':
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'detail': 'Permission denied - Super Admin only'}, status=403)
            return render(request, 'esswebapp/403.html', status=403)
        
        # Check module permission
        if self.required_module:
            if not can_access_module(request, self.required_module):
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return JsonResponse({'detail': 'Permission denied'}, status=403)
                return render(request, 'esswebapp/403.html', status=403)
        
        request.web_user = user_data
        return super().dispatch(request, *args, **kwargs)
    

class LoginView(View):
    """Handle web login for superadmin and regional admin"""
    template_name = 'esswebapp/index.html'
    
    def get(self, request):
        # If already logged in, redirect to dashboard
        if request.session.get('user'):
            return redirect('esswebapp:dashboard')
        form = LoginForm()
        return render(request, self.template_name, {'form': form})
    
    def post(self, request):
        form = LoginForm(request.POST)
        
        if not form.is_valid():
            return render(request, self.template_name, {
                'form': form,
                'error': 'Please fill in all required fields'
            })
        
        login_id = form.cleaned_data['login_id'].strip()
        password = form.cleaned_data['password']
        
        # Match by email OR mobile number (both unique on User)
        user = User.objects.select_related('role').filter(
            models.Q(email__iexact=login_id) | models.Q(phone_number=login_id),
            status=True,
        ).first()
        if user is None:
            return render(request, self.template_name, {
                'form': form,
                'error': 'User does not exists!'
            })
        
        # Check password using same hashing as APIS app
        if hash_password(password) != user.password:
            return render(request, self.template_name, {
                'form': form,
                'error': 'Incorrect password!'
            })
        
        # Check role - only SUPER_ADMIN and REGIONAL_ADMIN allowed
        role_code = user.role.role_code if user.role else None
        if role_code not in ALLOWED_WEB_ROLES:
            return render(request, self.template_name, {
                'form': form,
                'error': 'Access denied. Only administrators can log in.'
            })
        
        # Save user data in session
        request.session['user'] = {
            'user_id': user.id,
            'email': user.email,
            'name': user.name,
            'phone_number': user.phone_number,
            'role_id': user.role_id,
            'role_code': role_code,
            'role_name': user.role.role_name if user.role else None,
            'is_super_admin': role_code == 'SUPER_ADMIN',
            'is_regional_admin': role_code == 'REGIONAL_ADMIN',
            'last_login': str(datetime.now()),
        }
        request.session.set_expiry(86400)  # 24 hours
        request.session.modified = True
        
        # Update last login time
        user.last_login_time = str(datetime.now())
        user.save(update_fields=['last_login_time'])
        print("user", user)
        
        # Log successful login
        log_web_activity(request, "LOGIN", "Auth", record_id=user.id, record_name=user.name)
        
        return redirect('esswebapp:dashboard')


class LogoutView(View):
    """Handle web logout"""
    
    def get(self, request):
        # Log logout before flushing session
        user_data = request.session.get('user')
        if user_data:
            log_web_activity(request, 'LOGOUT', 'Auth', record_id=user_data.get('user_id'), record_name=user_data.get('name'))
        request.session.flush()
        return redirect('esswebapp:login')
    
    def post(self, request):
        # Log logout before flushing session
        user_data = request.session.get('user')
        if user_data:
            log_web_activity(request, 'LOGOUT', 'Auth', record_id=user_data.get('user_id'), record_name=user_data.get('name'))
        request.session.flush()
        return redirect('esswebapp:login')


class RootRedirectView(View):
    """Redirect root URL based on authentication status"""
    
    def get(self, request):
        if request.session.get('user'):
            print("red das")
            return redirect('esswebapp:dashboard')
        print("red log")
        return redirect('esswebapp:login')


# Protected views using LoginRequiredMixin
class DashboardView(PermissionRequiredMixin, View):
    template_name = 'esswebapp/pages/dashboard.html'
    required_module = 'dashboard'
    
    def get(self, request):
        # Check if it's an AJAX request for JSON data
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            action = request.GET.get('action')
            if action == 'stats':
                return self._dashboard_stats_api(request)
            elif action == 'activity':
                return self._dashboard_activity_api(request)
            elif action == 'attendance':
                return self._dashboard_attendance_api(request)
        
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def _dashboard_stats_api(self, request):
        """Return dashboard statistics."""
        log_web_activity(request, 'VIEW', 'Dashboard', data=dict(request.GET))
        now = datetime.now()
        start_of_month = datetime(now.year, now.month, 1)
        
        # Get filtered querysets based on user role
        centers_qs = get_user_accessible_centers_queryset(request)
        students_qs = get_user_accessible_students_queryset(request)
        teachers_qs = get_user_accessible_teachers_queryset(request)
        
        stats = {
            'centres': centers_qs.count(),
            'students': students_qs.count(),
            'teachers': teachers_qs.count(),
            'districts': District.objects.filter(status=True).count(),  # Districts not center-specific
            'centres_this_month': centers_qs.filter(created_on__gte=start_of_month).count(),
            'students_this_month': students_qs.filter(created_on__gte=start_of_month).count(),
            'teachers_this_month': teachers_qs.filter(created_on__gte=start_of_month).count(),
            'districts_this_month': District.objects.filter(status=True, created_on__gte=start_of_month).count(),
        }
        return JsonResponse(stats)
    
    def _dashboard_activity_api(self, request):
        """Return recent activity feed from ActivityLog."""
        log_web_activity(request, 'VIEW', 'Dashboard', data=dict(request.GET))
        
        limit = int(request.GET.get('limit', 4))
        
        # Get current user ID for filtering
        user_id = request.web_user.get('user_id')
        role_code = request.web_user.get('role_code')
        
        queryset = ActivityLog.objects.select_related()
        
        # Regional Admin only sees their own activities
        if role_code == 'REGIONAL_ADMIN':
            queryset = queryset.filter(user_id=user_id)
        
        activities = queryset.order_by('-created_on')[:limit]
        
        data = []
        for a in activities:
            data.append({
                'id': a.id,
                'action': a.action,
                'module': a.module,
                'message': a.message,
                'record_name': a.record_name,
                'user_name': a.user_name,
                'created_on': a.created_on.isoformat() if a.created_on else None,
            })
        
        return JsonResponse({'results': data})
    
    def _dashboard_attendance_api(self, request):
        """Return attendance data for chart based on selected range."""
        log_web_activity(request, 'VIEW', 'Dashboard', data=dict(request.GET))
        # Get range parameter (7, 30, or 'year')
        range_param = request.GET.get('range', '7')
        
        end_date = datetime.now().date()
        
        if range_param == 'year':
            # This year - Jan 1 to today
            start_date = datetime(end_date.year, 1, 1).date()
            # Group by month for year view
            return self._dashboard_attendance_yearly(request, start_date, end_date)
        else:
            # Days view - last N days
            try:
                days = int(range_param)
            except ValueError:
                days = 7
            start_date = end_date - timedelta(days=days - 1)
            return self._dashboard_attendance_daily(request, start_date, end_date)
    
    def _dashboard_attendance_daily(self, request, start_date, end_date):
        """Return daily attendance data for a date range."""
        print("start_date, end_date", start_date, end_date)
        
        # Get accessible center IDs for this user
        center_ids = get_user_accessible_center_ids(request)
        
        if center_ids is None:
            # Super admin - all centers
            center_ids = list(Center.objects.filter(status=True).values_list('id', flat=True))
        
        if not center_ids:
            return JsonResponse({'results': []})
        
        # Total enrolled students across accessible centers
        total_students = Student.objects.filter(center_id__in=center_ids, status=True).count()
        print("total_students", total_students)
        
        # Get daily present counts
        daily_present = StudentAttendance.objects.filter(
            center_id__in=center_ids,
            scan_date__date__gte=start_date,
            scan_date__date__lte=end_date,
            status=True,
            type=True
        ).values('scan_date__date').annotate(
            present=Count('student_id', distinct=True)
        )
        print("daily_present", daily_present)
        
        # Convert to dict for easy lookup
        present_by_date = {item['scan_date__date']: item['present'] for item in daily_present}
        
        # Build daily data
        daily_data = []
        current = start_date
        while current <= end_date:
            present = present_by_date.get(current, 0)
            print("current", current, "present", present)
            pct = int((present / total_students * 100)) if total_students > 0 else 0
            print("pct", pct)
            
            daily_data.append({
                'day': current.strftime('%a %d'),
                'date': current.isoformat(),
                'percentage': min(pct, 100),
                'present': present,
                'total': total_students
            })
            current += timedelta(days=1)
            
        print("daily_data", daily_data)
        
        return JsonResponse({'results': daily_data})
    
    def _dashboard_attendance_yearly(self, request, start_date, end_date):
        """Return monthly attendance data for the year."""
        # Get accessible center IDs for this user
        center_ids = get_user_accessible_center_ids(request)
        
        if center_ids is None:
            # Super admin - all centers
            center_ids = list(Center.objects.filter(status=True).values_list('id', flat=True))
        
        if not center_ids:
            return JsonResponse({'results': []})
        
        total_students = Student.objects.filter(center_id__in=center_ids, status=True).count()
        
        # Get daily present counts per center per day
        daily_present = StudentAttendance.objects.filter(
            center_id__in=center_ids,
            scan_date__date__gte=start_date,
            scan_date__date__lte=end_date,
            status=True,
            type=True
        ).values('center_id', 'scan_date__date').annotate(
            daily_present=Count('student_id', distinct=True)
        )
        
        # Get working days per month (Mon-Sat)
        month_data = {}
        current = datetime(start_date.year, 1, 1).date()
        while current <= end_date:
            month_key = f'{current.year}-{current.month:02d}'
            if month_key not in month_data:
                days_in_month = monthrange(current.year, current.month)[1]
                month_end = datetime(current.year, current.month, days_in_month).date()
                if month_end > end_date:
                    month_end = end_date
                
                # Count working days (Mon-Sat) in this month up to month_end
                working_days = 0
                d = datetime(current.year, current.month, 1).date()
                while d <= month_end:
                    if d.weekday() < 6:  # Mon-Sat
                        working_days += 1
                    d += timedelta(days=1)
                
                month_data[month_key] = {
                    'working_days': working_days,
                    'present': 0
                }
            
            # Move to next month
            if current.month == 12:
                current = datetime(current.year + 1, 1, 1).date()
            else:
                current = datetime(current.year, current.month + 1, 1).date()
        
        # Sum daily present counts per month
        for item in daily_present:
            date_val = item['scan_date__date']
            month_key = f'{date_val.year}-{date_val.month:02d}'
            if month_key in month_data:
                month_data[month_key]['present'] += item['daily_present']
        
        monthly_data = []
        current = datetime(start_date.year, 1, 1).date()
        month_names = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                      'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
        
        while current <= end_date:
            month_key = f'{current.year}-{current.month:02d}'
            data = month_data.get(month_key, {'working_days': 0, 'present': 0})
            working_days = data['working_days']
            present = data['present']
            
            # Percentage = present / (total_students * working_days) * 100
            max_possible = total_students * working_days
            pct = int((present / max_possible * 100)) if max_possible > 0 else 0
            
            monthly_data.append({
                'day': month_names[current.month - 1],
                'date': current.isoformat(),
                'percentage': min(pct, 100),
                'present': present,
                'total': total_students,
                'working_days': working_days
            })
            
            # Move to next month
            if current.month == 12:
                current = datetime(current.year + 1, 1, 1).date()
            else:
                current = datetime(current.year, current.month + 1, 1).date()
        
        return JsonResponse({'results': monthly_data})


class CentresView(PermissionRequiredMixin, View):
    template_name = 'esswebapp/pages/centres/educational-centre.html'
    required_module = 'centres'
    
    def get(self, request):
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})


class AttendanceView(PermissionRequiredMixin, View):
    template_name = 'esswebapp/pages/attendance/center-detail.html'
    required_module = 'attendance'
    
    def get(self, request):
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})


class CenterMonthlyAttendanceView(PermissionRequiredMixin, View):
    """Center monthly attendance summary page + API endpoint"""    
    required_module = 'attendance'
    
    def get(self, request):
        # Check if it's an AJAX request for JSON data
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return self._center_monthly_attendance_api(request)
        
        # Render the HTML page
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def _center_monthly_attendance_api(self, request):
        """Get monthly attendance summary for a center using single query."""
        log_web_activity(request, 'VIEW', 'Attendance', data=dict(request.GET))
        try:
            center_id = request.GET.get('center_id')
            year = request.GET.get('year')
            month = request.GET.get('month')
            
            if not center_id or not year or not month:
                return JsonResponse({'detail': 'Center ID, year, and month are required'}, status=400)
            
            # Check if user has access to this center
            accessible_center_ids = get_user_accessible_center_ids(request)
            if accessible_center_ids is not None and int(center_id) not in accessible_center_ids:
                return JsonResponse({'detail': 'Permission denied'}, status=403)
            
            result = get_center_monthly_attendance([int(center_id)], int(year), int(month))
            
            return JsonResponse({
                'center_id': int(center_id),
                'year': int(year),
                'month': int(month),
                'summary': result.get(int(center_id), {})
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class CenterAttendanceView(PermissionRequiredMixin, View):
    """Center Attendance list page + paginated API with student counts and attendance data"""
    template_name = 'esswebapp/pages/attendance/center-attendance.html'
    required_module = 'attendance'
    
    def get(self, request):
        print("request", request.path, request.GET)
        # Check if it's an AJAX request for JSON data
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            action = request.GET.get('action')
            if action == 'students_attendance':
                return self._get_center_students_attendance_api(request)
            return self._list_centers_attendance_api(request)
        
        # Render the HTML page
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def _get_centers_queryset(self):
        """Get centers ordered by created_on desc with related data"""
        return get_user_accessible_centers_queryset(self.request).select_related(
            'district', 'vidhan_sabha', 'panchayat', 'village'
        ).order_by('-created_on')

    def _list_centers_attendance_api(self, request):
        log_web_activity(request, 'VIEW', 'Attendance', data=dict(request.GET))
        try:
            # Get filter parameters
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            
            # Location filter parameters
            district_id = request.GET.get('district_id')
            vidhan_sabha_id = request.GET.get('vidhan_sabha_id')
            panchayat_id = request.GET.get('panchayat_id')
            village_id = request.GET.get('village_id')
            
            # Regional Admin filter
            regional_admin_id = request.GET.get('regional_admin_id')
            
            # Date range parameters for average attendance
            start_date = request.GET.get('start_date')
            end_date = request.GET.get('end_date')
            
            # Single center filter (for centre detail page)
            center_id = request.GET.get('center_id')
            
            queryset = self._get_centers_queryset()
            
            # Apply location filters
            if district_id:
                queryset = queryset.filter(district_id=district_id)
            if vidhan_sabha_id:
                queryset = queryset.filter(vidhan_sabha_id=vidhan_sabha_id)
            if panchayat_id:
                queryset = queryset.filter(panchayat_id=panchayat_id)
            if village_id:
                queryset = queryset.filter(village_id=village_id)
            
            # Apply regional admin filter
            if regional_admin_id:
                queryset = queryset.filter(assigned_regional_admin=regional_admin_id)
            
            # Apply center_id filter if provided
            if center_id:
                queryset = queryset.filter(id=center_id)
            
            # Apply search
            if search:
                queryset = queryset.filter(
                    models.Q(center_name__icontains=search) |
                    models.Q(address__icontains=search) |
                    models.Q(district__name__icontains=search) |
                    models.Q(vidhan_sabha__name__icontains=search) |
                    models.Q(panchayat__name__icontains=search) |
                    models.Q(village__name__icontains=search)
                )
            
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            centers_page = list(queryset[start:end])
            center_ids = [c.id for c in centers_page]
            
            # Use single helper function for all attendance data with date range
            attendance_data = get_center_attendance_data(center_ids, None, start_date, end_date)
            
            items = [
                self._serialize_center_attendance(c, attendance_data)
                for c in centers_page
            ]
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _serialize_center_attendance(self, center, attendance_data):
        """Serialize center with attendance data for the list view."""
        att = attendance_data.get(center.id, {})
        
        return {
            'id': center.id,
            'center_name': center.center_name,
            'address': center.address,
            'latitude': float(center.latitude) if center.latitude else None,
            'longitude': float(center.longitude) if center.longitude else None,
            'location_status': center.location_status,
            'assigned_teachers': center.assigned_teachers,
            'assigned_teacher_name': att.get('teacher_name'),
            'assigned_regional_admin': center.assigned_regional_admin,
            'assigned_regional_admin_name': att.get('regional_admin_name'),
            'student_count': att.get('total_students', 0),
            'attendance_pct': att.get('attendance_pct', 0),
            'total_students': att.get('total_students', 0),
            'present_students': att.get('present_students', 0),
            'district_id': center.district_id,
            'district_name': center.district.name if center.district else None,
            'vidhan_sabha_id': center.vidhan_sabha_id,
            'vidhan_sabha_name': center.vidhan_sabha.name if center.vidhan_sabha else None,
            'panchayat_id': center.panchayat_id,
            'panchayat_name': center.panchayat.name if center.panchayat else None,
            'village_id': center.village_id,
            'village_name': center.village.name if center.village else None,
            'created_on': center.created_on.isoformat() if center.created_on else None,
            'started_date': to_ist_isoformat(center.started_date) if center.started_date else None,
        }

    def _get_center_students_attendance_api(self, request):
        """Get all students for a center with their attendance status on a specific date."""
        logger.info(f'_get_center_students_attendance_api: center_id={request.GET.get("center_id")}, date={request.GET.get("date")}')
        # Log activity at the start - log everything coming from frontend
        log_web_activity(
            request=request,
            action='VIEW',
            module='StudentAttendance',
            data=dict(request.GET)
        )
        try:
            center_id = request.GET.get('center_id')
            attendance_date = request.GET.get('date')
            
            if not center_id:
                return JsonResponse({'detail': 'Center ID is required'}, status=400)
            
            # Check if user has access to this center
            accessible_center_ids = get_user_accessible_center_ids(request)
            if accessible_center_ids is not None and int(center_id) not in accessible_center_ids:
                return JsonResponse({'detail': 'Permission denied'}, status=403)
            
            try:
                center = Center.objects.get(id=center_id, status=True)
            except Center.DoesNotExist:
                return JsonResponse({'detail': 'Center not found'}, status=404)
                        
            result = get_center_students_attendance(int(center_id), attendance_date)
            
            return JsonResponse(result)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class ClassAttendanceLogsView(PermissionRequiredMixin, View):
    """Class Attendance Logs page + API for viewing class session logs"""
    template_name = 'esswebapp/pages/attendance/class-attendance-logs.html'
    required_module = 'attendance'
    
    def get(self, request):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            action = request.GET.get('action')
            if action == 'class_logs':
                return self._get_class_logs_api(request)
            if action == 'class_log_detail':
                return self._get_class_log_detail_api(request)
            if action == 'class_log_summary':
                return self._get_class_log_summary_api(request)
            if action == 'class_logs_export':
                return self._get_class_logs_export_api(request)
            if action == 'holidays_on_date':
                return self._get_holidays_on_date_api(request)
            if action == 'teacher_leaves_on_date':
                return self._get_teacher_leaves_on_date_api(request)
            return JsonResponse({'detail': 'Invalid action'}, status=400)
        
        return render(request, self.template_name, {
            'user': get_user_json(request.web_user),
            'GOOGLE_MAPS_API_KEY': GOOGLE_MAPS_API_KEY
        })

    def post(self, request):
        """Handle administrator actions for class attendance logs."""
        action = request.GET.get('action')
        if action != 'end_class':
            return JsonResponse({'detail': 'Invalid action'}, status=400)

        role_code = request.web_user.get('role_code')
        if role_code not in ['SUPER_ADMIN', 'REGIONAL_ADMIN']:
            return JsonResponse({'detail': 'Only administrators can end classes'}, status=403)

        accessible_center_ids = get_user_accessible_center_ids(request)
        try:
            payload = json.loads(request.body or '{}')
            class_id = int(payload.get('class_id', 0))
        except (TypeError, ValueError, json.JSONDecodeError):
            return JsonResponse({'detail': 'A valid class_id is required'}, status=400)

        if class_id <= 0:
            return JsonResponse({'detail': 'A valid class_id is required'}, status=400)

        try:
            with transaction.atomic():
                class_obj = ClassModel.objects.select_for_update().select_related(
                    'center'
                ).filter(id=class_id, active_status=True).first()

                if not class_obj:
                    return JsonResponse({'detail': 'Class not found'}, status=404)

                if (
                    accessible_center_ids is not None
                    and class_obj.center_id not in accessible_center_ids
                ):
                    return JsonResponse(
                        {'detail': 'You are not authorized to end a class at this centre'},
                        status=403
                    )

                if class_obj.status != 1 or class_obj.end_date:
                    return JsonResponse(
                        {'detail': 'Only an active class can be ended'},
                        status=409
                    )

                attendance_queryset = StudentAttendance.objects.filter(
                    class_obj_id=class_id,
                    status=True
                )
                if not attendance_queryset.exists():
                    return JsonResponse(
                        {'detail': 'Class cannot be ended because no attendance is marked'},
                        status=409
                    )

                present_count = attendance_queryset.filter(type=True).count()
                total_students = class_obj.total_students
                if total_students is None:
                    total_students = Student.objects.filter(
                        center_id=class_obj.center_id,
                        status=True
                    ).count()
                absent_count = max(total_students - present_count, 0)
                current_time = datetime.now()
                user_id = request.web_user.get('user_id')

                class_obj.end_date = current_time
                class_obj.status = 2
                class_obj.session_closed = True
                class_obj.present_count = present_count
                class_obj.absent_count = absent_count
                class_obj.closed_by_id = user_id
                class_obj.updated_by = user_id
                class_obj.updated_on = current_time
                class_obj.save(update_fields=[
                    'end_date',
                    'status',
                    'session_closed',
                    'present_count',
                    'absent_count',
                    'closed_by',
                    'updated_by',
                    'updated_on'
                ])

                attendance_student_ids = attendance_queryset.values_list(
                    'student_id', flat=True
                )
                Student.objects.filter(
                    center_id=class_obj.center_id,
                    id__in=attendance_student_ids
                ).update(
                    active_class_status=False,
                    updated_by=user_id,
                    updated_on=current_time
                )

                Center.objects.filter(id=class_obj.center_id).update(
                    class_status=False,
                    updated_by=user_id,
                    updated_on=current_time
                )

            log_web_activity(
                request,
                'END_CLASS',
                'ClassAttendanceLogs',
                record_id=class_obj.id,
                record_name=class_obj.name,
                data={
                    'present_count': present_count,
                    'absent_count': absent_count,
                    'ended_by_role': role_code
                }
            )

            try:
                admin_user = User.objects.filter(id=user_id).first()
                ClassActivityLog.objects.create(
                    user_id=user_id,
                    user_name=admin_user.name if admin_user else request.web_user.get('name', ''),
                    user_mobile=admin_user.phone_number if admin_user else '',
                    user_role=role_code,
                    center_id=class_obj.center_id,
                    center_name=class_obj.center.center_name if class_obj.center else '',
                    center_latitude=class_obj.center.latitude if class_obj.center else None,
                    center_longitude=class_obj.center.longitude if class_obj.center else None,
                    class_id=class_obj.id,
                    class_name=class_obj.name or '',
                    action='CLASS_ENDED',
                    status='SUCCESS',
                    reason='Class ended by administrator from class attendance logs',
                    attendance_count=present_count,
                    ip_address=get_client_ip(request),
                    user_agent=request.META.get('HTTP_USER_AGENT', '')[:500]
                )
            except Exception:
                logger.exception('Failed to write class activity log for class %s', class_id)

            return JsonResponse({
                'status': True,
                'message': 'Class ended successfully',
                'class_id': class_obj.id,
                'present_count': present_count,
                'absent_count': absent_count
            })
        except Exception as exc:
            logger.exception('Failed to end class %s from class logs', class_id)
            return JsonResponse({'detail': str(exc)}, status=500)
    
    def _get_class_logs_queryset(self, request):
        """Get classes with attendance data for the user's accessible centers"""
        accessible_center_ids = get_user_accessible_center_ids(request)
        if accessible_center_ids is not None:
            return ClassModel.objects.filter(center_id__in=accessible_center_ids, active_status=True, status__in=[1, 2, 3])
        return ClassModel.objects.filter(active_status=True, status__in=[1, 2, 3])

    def _get_attendance_counts_for_class_date(self, cls, filter_date):
        """
        Calculate present/absent counts for a class on a specific date.
        Includes ALL active students enrolled in the center.
        
        Returns: (present, absent, has_records)
        - has_records = True if ANY attendance record exists for this class/date
        - has_records = False if NO attendance records exist (teacher didn't take attendance)
        
        Logic:
        - If has_records=True: students with record type=True -> Present, type=False -> Absent, no record -> Absent
        - If has_records=False: No attendance was taken, return (0, 0, False) to indicate 'No Attendance'
        """
        if not cls.center_id:
            return 0, 0, False
        
        # Get all active students enrolled in this center
        enrolled_students = Student.objects.filter(
            center_id=cls.center_id,
            status=True
        ).values_list('id', flat=True)
        
        if not enrolled_students:
            return 0, 0, False
        
        # Get attendance records for these students on this date for this class
        attendance_records = cls.attendances.filter(
            status=True,
            scan_date__date=filter_date,
            student_id__in=enrolled_students
        ).values_list('student_id', 'type')
        
        # Check if ANY attendance records exist at all
        has_records = len(attendance_records) > 0
        
        if not has_records:
            # No attendance marked at all by teacher
            return 0, 0, False
        
        # Build lookup: student_id -> type (True=Present, False=Absent)
        attendance_by_student = {sid: t for sid, t in attendance_records}
        
        present = 0
        absent = 0
        
        for student_id in enrolled_students:
            if student_id in attendance_by_student:
                if attendance_by_student[student_id] is True:
                    present += 1
                else:
                    absent += 1
            else:
                # No attendance record for this student = Absent
                absent += 1
        
        return present, absent, True
    
    def _get_class_logs_api(self, request):
        # Log activity at the start - log everything coming from frontend
        log_web_activity(request=request,action='VIEW',module='ClassAttendanceLogs',data=dict(request.GET))
        try:
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            
            # Single date parameter (date-centric view)
            filter_date = request.GET.get('date')
            logger.info(f'_get_class_logs_api: filter_date={filter_date}')
            status_filter = request.GET.get('status')
            center_id = request.GET.get('center_id')
            teacher_id = request.GET.get('teacher_id')
            regional_admin_id = request.GET.get('regional_admin_id')
            
            # Get accessible centers for the user
            accessible_center_ids = get_user_accessible_center_ids(request)
            if accessible_center_ids is None:
                # Super admin - get all centers with active classes
                center_queryset = Center.objects.filter(status=True)
            else:
                center_queryset = Center.objects.filter(id__in=accessible_center_ids, status=True)
            
            # Apply regional_admin filter
            if regional_admin_id:
                try:
                    center_queryset = center_queryset.filter(assigned_regional_admin=int(regional_admin_id))
                except (ValueError, TypeError):
                    pass
            
            # Apply center filter
            if center_id:
                center_queryset = center_queryset.filter(id=center_id)
            
            # Apply search on center name
            if search:
                center_queryset = center_queryset.filter(center_name__icontains=search)
            
            # Add select_related for district and village
            center_queryset = center_queryset.select_related('district', 'village')
            
            # Get all classes for these centers with active_status=True and relevant statuses
            class_queryset = ClassModel.objects.filter(
                center__in=center_queryset,
                active_status=True,
                status__in=[1, 2, 3]  # Active, Completed, Cancelled
            ).select_related(
                'center', 'center__district', 'center__village'
            ).prefetch_related(
                'attendances'
            )
            
            if teacher_id:
                class_queryset = class_queryset.filter(users_id=teacher_id)
            
            # Filter by date if provided - only classes that STARTED on this exact date
            if filter_date:
                try:
                    filter_date_obj = datetime.strptime(filter_date, '%Y-%m-%d').date()
                    class_queryset = class_queryset.filter(started_date__date=filter_date_obj)
                except:
                    pass
            
            classes = list(class_queryset)
            
            # Build center-level data for the selected date
            center_data = []
            centers = list(center_queryset)
            
            now = datetime.now()
            
            if filter_date:
                try:
                    filter_date_obj = datetime.strptime(filter_date, '%Y-%m-%d').date()
                except:
                    filter_date_obj = now.date()
            else:
                filter_date_obj = now.date()
            
            logger.info(f'_get_class_logs_api: filter_date_obj={filter_date_obj}, today={now.date()}')
            
            for center in centers:
                # Find ALL classes for this center (not just filtered by date range)
                center_all_classes = [c for c in classes if c.center_id == center.id]
                
                # First check: Is there ANY class that STARTED on this exact date?
                class_on_date = None
                for cls in center_all_classes:
                    if cls.started_date and cls.started_date.date() == filter_date_obj:
                        class_on_date = cls
                        break
                    
                print(f"Center {center.center_name} ({center.id}) - class_on_date: {class_on_date}")
                
                if class_on_date:
                    # There IS a class that started on this exact date
                    # Check for holiday on filter_date for this center
                    holiday = Holidays.objects.filter(
                        holiday_centers__center_id=center.id,
                        holiday_centers__status=True,
                        status=True,
                        start_date__date__lte=filter_date_obj,
                        end_date__date__gte=filter_date_obj
                    ).first()
                    
                    # Check if class was cancelled for this date
                    cancelled_for_date = False
                    if class_on_date.cancel_date and class_on_date.cancel_date.date() == filter_date_obj:
                        cancelled_for_date = True
                    
                    if holiday:
                        status_info = {
                            'key': 'holiday',
                            'label': 'Holiday',
                            'color': '#f59e0b',
                            'icon': '🎉',
                            'tooltip': f'Holiday: {holiday.name}',
                            'present': 0,
                            'absent': 0,
                            'gross_hours': 0
                        }
                    elif cancelled_for_date:
                        status_info = {
                            'key': 'cancelled',
                            'label': 'Cancelled',
                            'color': '#dc2626',
                            'icon': '✕',
                            'tooltip': f'Class cancelled on {class_on_date.cancel_date.strftime("%d %b %Y %I:%M %p")}',
                            'present': 0,
                            'absent': 0,
                            'gross_hours': 0
                        }
                    else:
                        # Use the class status logic for the specific date
                        print(f"Getting status info for class {class_on_date.id} on date {filter_date_obj}")
                        status_info = self._get_status_info_for_date(class_on_date, filter_date_obj)
                    
                    center_data.append({
                        'center': center,
                        'class_obj': class_on_date,
                        'status_info': status_info,
                        'filter_date': filter_date_obj,
                    })
                else:
                    # NO class started on this exact date for this center
                    # Check holiday
                    holiday = Holidays.objects.filter(
                        holiday_centers__center_id=center.id,
                        holiday_centers__status=True,
                        status=True,
                        start_date__date__lte=filter_date_obj,
                        end_date__date__gte=filter_date_obj
                    ).first()
                    
                    if holiday:
                        status_info = {
                            'key': 'holiday',
                            'label': 'Holiday',
                            'color': '#f59e0b',
                            'icon': '🎉',
                            'tooltip': f'Holiday: {holiday.name}',
                            'present': 0,
                            'absent': 0,
                            'gross_hours': 0
                        }
                    else:
                        if filter_date_obj == now.date():
                            status_info = {
                                'key': 'not_started',
                                'label': 'Class Not Started',
                                'color': '#6b7280',
                                'icon': '—',
                                'tooltip': 'Class not started yet for today',
                                'present': 0,
                                'absent': 0,
                                'gross_hours': 0
                            }
                        else:
                            status_info = {
                                'key': 'no_class',
                                'label': 'Class Not Held',
                                'color': '#6b7280',
                                'icon': '—',
                                'tooltip': 'No class held on this date',
                                'present': 0,
                                'absent': 0,
                                'gross_hours': 0
                            }
                    
                    center_data.append({
                        'center': center,
                        'class_obj': None,  # No class on this date
                        'status_info': status_info,
                        'filter_date': filter_date_obj,
                    })
            
            # Apply status filter if provided
            if status_filter:
                center_data = [cd for cd in center_data if cd['status_info']['key'] == status_filter]
            
            # Sort: centers with classes first, then by center name
            center_data.sort(key=lambda x: (x['class_obj'] is None, x['center'].center_name or ''))
            
            total = len(center_data)
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            center_data_page = center_data[start:end]
            
            items = [self._serialize_center_log(cd) for cd in center_data_page]
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            import traceback
            traceback.print_exc()
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _get_class_log_detail_api(self, request):
        logger.info(f'_get_class_log_detail_api: class_id={request.GET.get("class_id")}')
        # Log activity at the start - log everything coming from frontend
        log_web_activity(
            request=request,
            action='VIEW',
            module='ClassAttendanceLogs',
            data=dict(request.GET)
        )
        try:
            class_id = request.GET.get('class_id')
            if not class_id:
                return JsonResponse({'detail': 'Class ID required'}, status=400)
            
            try:
                cls = self._get_class_logs_queryset(request).select_related(
                    'center', 'center__district', 'center__village', 'closed_by'
                ).prefetch_related(
                    Prefetch('attendances', queryset=StudentAttendance.objects.filter(status=True).select_related('student__center'))
                ).get(id=class_id)
            except ClassModel.DoesNotExist:
                return JsonResponse({'detail': 'Class not found'}, status=404)
            
            return JsonResponse(self._serialize_class_log_detail(cls))
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _get_class_log_summary_api(self, request):
        """Returns summary counts for each status type (for dashboard counters)
        Works with the date-centric view - shows counts per center for the selected date."""
        logger.info(f'_get_class_log_summary_api: date={request.GET.get("date")}, center_id={request.GET.get("center_id")}, teacher_id={request.GET.get("teacher_id")}')
        # Log activity at the start - log everything coming from frontend
        log_web_activity(
            request=request,
            action='VIEW',
            module='ClassAttendanceLogs',
            data=dict(request.GET)
        )
        try:
            # Get accessible centers for the user
            accessible_center_ids = get_user_accessible_center_ids(request)
            if accessible_center_ids is None:
                # Super admin - get all centers with active classes
                center_queryset = Center.objects.filter(status=True)
            else:
                center_queryset = Center.objects.filter(id__in=accessible_center_ids, status=True)
            
            # Apply filters
            search = request.GET.get('search', '').strip().lower()
            filter_date = request.GET.get('date')
            center_id = request.GET.get('center_id')
            teacher_id = request.GET.get('teacher_id')
            regional_admin_id = request.GET.get('regional_admin_id')
            
            if center_id:
                center_queryset = center_queryset.filter(id=center_id)
            if regional_admin_id:
                try:
                    center_queryset = center_queryset.filter(assigned_regional_admin=int(regional_admin_id))
                except (ValueError, TypeError):
                    pass
            if search:
                center_queryset = center_queryset.filter(center_name__icontains=search)
            
            # Add select_related for district and village to avoid N+1 queries
            center_queryset = center_queryset.select_related('district', 'village')
            
            # Get all classes for these centers with active_status=True and relevant statuses
            class_queryset = ClassModel.objects.filter(
                center__in=center_queryset,
                active_status=True,
                status__in=[1, 2, 3]  # Active, Completed, Cancelled
            ).select_related(
                'center', 'center__district', 'center__village'
            ).prefetch_related(
                'attendances'
            )
            
            if teacher_id:
                class_queryset = class_queryset.filter(users_id=teacher_id)
            
            # Filter by date if provided - only classes that STARTED on this exact date
            if filter_date:
                try:
                    filter_date_obj = datetime.strptime(filter_date, '%Y-%m-%d').date()
                    class_queryset = class_queryset.filter(started_date__date=filter_date_obj)
                except:
                    filter_date_obj = now.date()
            else:
                filter_date_obj = now.date()
            
            classes = list(class_queryset)
            
            now = datetime.now()
            
            summary = {
                'total': 0,
                'in_progress': 0,
                'active_ended': 0,
                'active_ended_no_att': 0,
                'completed': 0,
                'completed_no_attendance': 0,
                'cancelled': 0,
                'holiday': 0,
                'teacher_leave': 0,
                'not_started': 0,
                'no_class': 0,
                'total_students': 0,
                'total_students_in_class': 0,
                'total_present': 0,
                'total_absent': 0
            }
            
            centers = list(center_queryset)
            
            for center in centers:
                center_all_classes = [c for c in classes if c.center_id == center.id]
                
                # First check: Is there ANY class that STARTED on this exact date?
                class_on_date = None
                for cls in center_all_classes:
                    if cls.started_date and cls.started_date.date() == filter_date_obj:
                        class_on_date = cls
                        break
                
                if class_on_date:
                    holiday = Holidays.objects.filter(
                        holiday_centers__center_id=center.id,
                        holiday_centers__status=True,
                        status=True,
                        start_date__date__lte=filter_date_obj,
                        end_date__date__gte=filter_date_obj
                    ).first()
                    
                    cancelled_for_date = False
                    if class_on_date.cancel_date and class_on_date.cancel_date.date() == filter_date_obj:
                        cancelled_for_date = True
                    
                    # Count present/absent for this class using correct logic (includes enrolled students without attendance as absent)
                    present_count, absent_count, has_records = self._get_attendance_counts_for_class_date(class_on_date, filter_date_obj)
                    summary['total_present'] += present_count
                    summary['total_absent'] += absent_count
                    
                    if holiday:
                        summary['holiday'] += 1
                    elif cancelled_for_date:
                        summary['cancelled'] += 1
                    else:
                        status_info = self._get_status_info_for_date(class_on_date, filter_date_obj)
                        key = status_info['key']
                        if key in summary:
                            summary[key] += 1
                        else:
                            summary[key] = summary.get(key, 0) + 1
                else:
                    # NO class started on this exact date for this center
                    holiday = Holidays.objects.filter(
                        holiday_centers__center_id=center.id,
                        holiday_centers__status=True,
                        status=True,
                        start_date__date__lte=filter_date_obj,
                        end_date__date__gte=filter_date_obj
                    ).first()
                    
                    if holiday:
                        summary['holiday'] += 1
                    else:
                        if filter_date_obj == now.date():
                            summary['not_started'] += 1
                        else:
                            summary['no_class'] += 1
                
                # Get total students from Student table (active students for this center) - ALWAYS
                total_students = Student.objects.filter(center_id=center.id, status=True).count()
                summary['total_students'] += total_students
                # Students belonging to centers where a class started on this date
                if class_on_date:
                    summary['total_students_in_class'] += total_students

                # Check for teacher leaves on this date for this center
                teacher_leaves = TeacherLeaves.objects.filter(
                    center_id=center.id,
                    status=True,
                    start_date__date__lte=filter_date_obj,
                    end_date__date__gte=filter_date_obj
                ).count()
                summary['teacher_leave'] += teacher_leaves

                summary['total'] += 1
            
            return JsonResponse(summary)
        except Exception as e:
            import traceback
            traceback.print_exc()
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _get_status_info(self, cls):
        """Determine status and color for a class log based on date and attendance.
        
        Cases:
        1. status=3 → Cancelled
        2. status=2 → Completed (regardless of date)
        3. status=1 (Active):
           - If class date is today → In Progress
           - For other dates:
             a. Has start & end time + attendance marked → Completed
             b. Has start & end time + no attendance → Completed (No Attendance)
             c. Has start, no end time + no attendance → Not Ended (No Attendance)
             d. Has start, no end time + attendance marked → Ended (Not Closed)
        4. Holiday takes precedence over all except Cancelled
        5. Future date → Not Started
        6. No start date / status=0 → No Class
        """
        now = datetime.now()
        
        # 1. Cancelled (highest priority after holiday check)
        if cls.status == 3:
            return {
                'key': 'cancelled',
                'label': 'Cancelled',
                'color': '#dc2626',
                'icon': '✕',
                'tooltip': f'Class was cancelled' + (f' on {cls.cancel_date.strftime("%d %b %Y %I:%M %p")}' if cls.cancel_date else '')
            }
        
        # No start date / status 0
        if cls.status == 0 or not cls.started_date:
            return {
                'key': 'no_class',
                'label': 'No Class',
                'color': '#6b7280',
                'icon': '—',
                'tooltip': 'Class not scheduled'
            }
        
        class_date = cls.started_date.date()
        today = now.date()
        
        # Check if it's a holiday (takes precedence over most statuses)
        holiday = None
        if cls.center_id:
            holiday = Holidays.objects.filter(
                holiday_centers__center_id=cls.center_id,
                holiday_centers__status=True,
                status=True,
                start_date__date__lte=class_date,
                end_date__date__gte=class_date
            ).first()
        
        if holiday:
            return {
                'key': 'holiday',
                'label': 'Holiday',
                'color': '#f59e0b',
                'icon': '🎉',
                'tooltip': f'Holiday: {holiday.name}'
            }
        
        # Future date
        if cls.started_date > now:
            return {
                'key': 'no_class',
                'label': 'Not Started',
                'color': '#6b7280',
                'icon': '—',
                'tooltip': f'Class scheduled for {cls.started_date.strftime("%d %b %Y")}'
            }
        
        # 2. Status 2 = Completed (regardless of date, if not holiday)
        if cls.status == 2:
            duration = 0
            gross_hours = 0
            if cls.end_date and cls.started_date:
                duration = cls.end_date - cls.started_date
                hours = duration.total_seconds() / 3600
                gross_hours = round(hours, 2)
            
            present, absent, has_records = self._get_attendance_counts_for_class_date(cls, cls.started_date.date())
            
            if has_records:
                return {
                    'key': 'completed',
                    'label': 'Completed',
                    'color': '#16a34a',
                    'icon': '✓',
                    'tooltip': f'Class completed · {gross_hours}h · {present} present, {absent} absent',
                    'gross_hours': gross_hours,
                    'present': present,
                    'absent': absent
                }
            else:
                return {
                    'key': 'completed_no_attendance',
                    'label': 'Completed (No Attendance)',
                    'color': '#f59e0b',
                    'icon': '⚠',
                    'tooltip': f'Class completed · {gross_hours}h · No attendance marked',
                    'gross_hours': gross_hours,
                    'present': 0,
                    'absent': 0
                }
        
        # 3. Status 1 = Active
        if cls.status == 1:
            # 3a. Today's class with no end_date = In Progress
            if class_date == today and not cls.end_date:
                return {
                    'key': 'in_progress',
                    'label': 'In Progress',
                    'color': '#8b5cf6',
                    'icon': '▶',
                    'tooltip': 'Class is currently in progress'
                }
            
            # For other dates (past dates)
            if cls.end_date and cls.started_date:
                # Has start and end time
                duration = cls.end_date - cls.started_date
                hours = duration.total_seconds() / 3600
                gross_hours = round(hours, 2)
                
                present, absent, has_records = self._get_attendance_counts_for_class_date(cls, cls.started_date.date())
                
                if has_records:
                    # 4a. Has start & end time + attendance marked → Completed
                    return {
                        'key': 'completed',
                        'label': 'Completed',
                        'color': '#16a34a',
                        'icon': '✓',
                        'tooltip': f'Class completed · {gross_hours}h · {present} present, {absent} absent',
                        'gross_hours': gross_hours,
                        'present': present,
                        'absent': absent
                    }
                else:
                    # 4b. Has start & end time + no attendance → Completed (No Attendance)
                    return {
                        'key': 'completed_no_attendance',
                        'label': 'Completed (No Attendance)',
                        'color': '#f59e0b',
                        'icon': '⚠',
                        'tooltip': f'Class completed · {gross_hours}h · No attendance marked',
                        'gross_hours': gross_hours,
                        'present': 0,
                        'absent': 0
                    }
            else:
                # No end_date
                present, absent, has_records = self._get_attendance_counts_for_class_date(cls, cls.started_date.date())
                
                if has_records:
                    # 4d. Has start, no end time + attendance marked → Ended (Not Closed)
                    return {
                        'key': 'active_ended',
                        'label': 'Ended (Not Closed)',
                        'color': '#3b82f6',
                        'icon': '⏱',
                        'tooltip': f'Class ended but not closed · {present} present, {absent} absent',
                        'present': present,
                        'absent': absent
                    }
                else:
                    # 4c. Has start, no end time + no attendance → Not Ended (No Attendance)
                    return {
                        'key': 'active_ended_no_att',
                        'label': 'Not Ended (No Attendance)',
                        'color': '#3b82f6',
                        'icon': '⏱',
                        'tooltip': 'Class not ended · No attendance marked',
                        'present': 0,
                        'absent': 0
                    }
        
        # Default fallback
        return {
            'key': 'unknown',
            'label': 'Unknown',
            'color': '#6b7280',
            'icon': '?',
            'tooltip': 'Unknown status'
        }
    
    def _get_status_info_for_date(self, cls, filter_date):
        """Determine status for a class on a specific filter date.
        
        This is used for the date-centric view where we show status per center per date.
        
        Logic per user requirements:
        - For status=2: Always Completed (with or without attendance)
        - For status=3: Cancelled
        - For status=1 (Active):
            - If class_date == today and no end_date: In Progress
            - If class_date == today and has end_date: Completed (with or without attendance)
            - If class_date < today (past date):
                - Has end_date: Completed (with or without attendance)
                - No end_date:
                    - Has attendance: Not Ended - active_ended
                    - No attendance: Not Ended (No Attendance) - active_ended_no_att
            - If class_date > today (future): Not Started
        - For status=0 or no start_date or no class for that center:
            - Today: Not Started
            - Other: No Class
        """
        now = datetime.now()
        today = now.date()
        class_date = cls.started_date.date() if cls.started_date else None
        
        # Cancelled check - status 3
        if cls.status == 3:
            if cls.cancel_date and cls.cancel_date.date() == filter_date:
                return {
                    'key': 'cancelled',
                    'label': 'Cancelled',
                    'color': '#dc2626',
                    'icon': '✕',
                    'tooltip': f'Class cancelled on {cls.cancel_date.strftime("%d %b %Y %I:%M %p")}',
                    'present': 0,
                    'absent': 0,
                    'gross_hours': 0
                }
        
        # No start date / status 0
        if cls.status == 0 or not cls.started_date:
            if filter_date == today:
                return {
                    'key': 'not_started',
                    'label': 'Class Not Started',
                    'color': '#6b7280',
                    'icon': '—',
                    'tooltip': 'Class not started yet for today',
                    'present': 0,
                    'absent': 0,
                    'gross_hours': 0
                }
            else:
                return {
                    'key': 'no_class',
                    'label': 'Class Not Held',
                    'color': '#6b7280',
                    'icon': '—',
                    'tooltip': 'No class scheduled for this date',
                    'present': 0,
                    'absent': 0,
                    'gross_hours': 0
                }
        
        # Status 2 = Completed (regardless of date)
        if cls.status == 2:
            duration = 0
            gross_hours = 0
            if cls.end_date and cls.started_date:
                duration = cls.end_date - cls.started_date
                hours = duration.total_seconds() / 3600
                gross_hours = round(hours, 2)
            
            present, absent, has_records = self._get_attendance_counts_for_class_date(cls, filter_date)
            
            if has_records:
                return {
                    'key': 'completed',
                    'label': 'Completed',
                    'color': '#16a34a',
                    'icon': '✓',
                    'tooltip': f'Class completed · {gross_hours}h · {present} present, {absent} absent',
                    'gross_hours': gross_hours,
                    'present': present,
                    'absent': absent
                }
            else:
                return {
                    'key': 'completed_no_attendance',
                    'label': 'Completed (No Attendance)',
                    'color': '#f59e0b',
                    'icon': '⚠',
                    'tooltip': f'Class completed · {gross_hours}h · No attendance marked',
                    'gross_hours': gross_hours,
                    'present': 0,
                    'absent': 0
                }
        
        # Status 1 = Active
        if cls.status == 1:
            # Future class relative to filter_date
            if class_date and class_date > filter_date:
                return {
                    'key': 'not_started',
                    'label': 'Not Started',
                    'color': '#6b7280',
                    'icon': '—',
                    'tooltip': f'Class scheduled for {cls.started_date.strftime("%d %b %Y")}',
                    'present': 0,
                    'absent': 0,
                    'gross_hours': 0
                }
            
            # Class date matches filter_date (today)
            if class_date == filter_date:
                if not cls.end_date:
                    # Today's class with no end_date = In Progress
                    if filter_date == today:
                        present, absent, has_records = self._get_attendance_counts_for_class_date(cls, filter_date)
                        return {
                            'key': 'in_progress',
                            'label': 'In Progress',
                            'color': '#8b5cf6',
                            'icon': '▶',
                            'tooltip': 'Class is currently in progress',
                            'present': present,
                            'absent': absent,
                            'gross_hours': 0
                        }
                    else:
                        # Past date (same day class but filter_date is in past) - no end_date means Not Ended
                        present, absent, has_records = self._get_attendance_counts_for_class_date(cls, filter_date)
                        if has_records:
                            return {
                                'key': 'active_ended',
                                'label': 'Not Ended',
                                'color': '#3b82f6',
                                'icon': '⏱',
                                'tooltip': f'Class not closed · {present} present, {absent} absent',
                                'present': present,
                                'absent': absent,
                                'gross_hours': 0
                            }
                        else:
                            return {
                                'key': 'active_ended_no_att',
                                'label': 'Not Ended (No Attendance)',
                                'color': '#3b82f6',
                                'icon': '⏱',
                                'tooltip': 'Class not ended · No attendance marked',
                                'present': 0,
                                'absent': 0,
                                'gross_hours': 0
                            }
                else:
                    # Has end_date on same day
                    duration = cls.end_date - cls.started_date
                    hours = duration.total_seconds() / 3600
                    gross_hours = round(hours, 2)
                    present, absent, has_records = self._get_attendance_counts_for_class_date(cls, filter_date)
                    if has_records:
                        return {
                            'key': 'completed',
                            'label': 'Completed',
                            'color': '#16a34a',
                            'icon': '✓',
                            'tooltip': f'Class completed · {gross_hours}h · {present} present, {absent} absent',
                            'gross_hours': gross_hours,
                            'present': present,
                            'absent': absent
                        }
                    else:
                        return {
                            'key': 'completed_no_attendance',
                            'label': 'Completed (No Attendance)',
                            'color': '#f59e0b',
                            'icon': '⚠',
                            'tooltip': f'Class completed · {gross_hours}h · No attendance marked',
                            'gross_hours': gross_hours,
                            'present': 0,
                            'absent': 0
                        }
            
            # Class started before filter_date (past date)
            if class_date and class_date < filter_date:
                if cls.end_date:
                    # Has end time - Completed (with or without attendance)
                    duration = cls.end_date - cls.started_date
                    hours = duration.total_seconds() / 3600
                    gross_hours = round(hours, 2)
                    present, absent, has_records = self._get_attendance_counts_for_class_date(cls, filter_date)
                    if has_records:
                        return {
                            'key': 'completed',
                            'label': 'Completed',
                            'color': '#16a34a',
                            'icon': '✓',
                            'tooltip': f'Class completed · {gross_hours}h · {present} present, {absent} absent',
                            'gross_hours': gross_hours,
                            'present': present,
                            'absent': absent
                        }
                    else:
                        return {
                            'key': 'completed_no_attendance',
                            'label': 'Completed (No Attendance)',
                            'color': '#f59e0b',
                            'icon': '⚠',
                            'tooltip': f'Class completed · {gross_hours}h · No attendance marked',
                            'gross_hours': gross_hours,
                            'present': 0,
                            'absent': 0
                        }
                else:
                    # No end_date
                    present, absent, has_records = self._get_attendance_counts_for_class_date(cls, filter_date)
                    if has_records:
                        return {
                            'key': 'active_ended',
                            'label': 'Not Ended',
                            'color': '#3b82f6',
                            'icon': '⏱',
                            'tooltip': f'Class not closed · {present} present, {absent} absent',
                            'present': present,
                            'absent': absent,
                            'gross_hours': 0
                        }
                    else:
                        return {
                            'key': 'active_ended_no_att',
                            'label': 'Not Ended (No Attendance)',
                            'color': '#3b82f6',
                            'icon': '⏱',
                            'tooltip': 'Class not ended · No attendance marked',
                            'present': 0,
                            'absent': 0,
                            'gross_hours': 0
                        }
        
        # Default fallback
        return {
            'key': 'unknown',
            'label': 'Unknown',
            'color': '#6b7280',
            'icon': '?',
            'tooltip': 'Unknown status',
            'present': 0,
            'absent': 0,
            'gross_hours': 0
        }
    
    def _serialize_class_log(self, cls):
        status_info = self._get_status_info(cls)
        
        teacher_name = None
        if cls.users_id:
            try:
                teacher = User.objects.filter(id=cls.users_id).first()
                teacher_name = teacher.name if teacher else None
            except:
                pass
        
        closed_by_name = cls.closed_by.name if cls.closed_by else None
        
        return {
            'id': cls.id,
            'class_enrolment_id': cls.class_enrolment_id,
            'name': cls.name,
            'teacher_name': teacher_name,
            'teacher_id': cls.users_id,
            'center_name': cls.center.center_name if cls.center else None,
            'center_id': cls.center.id if cls.center else None,
            'village_name': cls.center.village.name if cls.center and cls.center.village else None,
            'district_name': cls.center.district.name if cls.center and cls.center.district else None,
            'latitude': float(cls.center.latitude) if cls.center and cls.center.latitude else None,
            'longitude': float(cls.center.longitude) if cls.center and cls.center.longitude else None,
            'started_date': to_ist_isoformat(cls.started_date) if cls.started_date else None,
            'end_date': to_ist_isoformat(cls.end_date) if cls.end_date else None,
            'status': cls.status,
            'status_display': cls.get_status_display() if cls.status else None,
            'session_closed': cls.session_closed,
            'closed_by': closed_by_name,
            'cancel_date': to_ist_isoformat(cls.cancel_date) if cls.cancel_date else None,
            'cancel_reason': cls.reason,
            'status_info': status_info,
            'total_students': cls.total_students or 0,
        }
    
    def _serialize_class_log_detail(self, cls):
        base = self._serialize_class_log(cls)
        
        attendances = list(cls.attendances.select_related('student').all())
        
        students_data = []
        for att in attendances:
            student = att.student
            students_data.append({
                'id': att.id,
                'student_id': student.id if student else None,
                'student_name': student.full_name if student else None,
                'enrollment_number': student.enrollment_id if student else None,
                'scan_date': to_ist_isoformat(att.scan_date) if att.scan_date else None,
                'attendance_type': att.attendance_type,
                'location_verified': att.location_verified,
                'captured_latitude': float(att.captured_latitude) if att.captured_latitude else None,
                'captured_longitude': float(att.captured_longitude) if att.captured_longitude else None,
                'status': att.type,
                'manual_reason': att.manual_reason,
            })
        
        present_count = sum(1 for a in attendances if a.type is True)
        absent_count = sum(1 for a in attendances if a.type is False)
        
        base.update({
            'students': students_data,
            'present_count': present_count,
            'absent_count': absent_count,
            'total_marked': len(attendances),
        })
        
        return base

    def _serialize_center_log(self, center_data):
        """Serialize center-level data for date-centric view"""
        center = center_data['center']
        class_obj = center_data.get('class_obj')
        status_info = center_data.get('status_info', {})
        filter_date = center_data.get('filter_date')
        
        teacher_name = None
        teacher_id = None
        
        # First try to get teacher from class object (for started classes)
        if class_obj and class_obj.users_id:
            teacher_id = class_obj.users_id
        # If no class or no teacher on class, fall back to center's assigned_teachers
        elif center.assigned_teachers:
            teacher_id = center.assigned_teachers
        
        if teacher_id:
            try:
                teacher = User.objects.filter(id=teacher_id).first()
                teacher_name = teacher.name if teacher else None
            except Exception:
                pass

        attendance_marked = False
        if class_obj and class_obj.status == 1 and not class_obj.end_date:
            attendance_marked = class_obj.attendances.filter(status=True).exists()
        can_end = bool(
            class_obj
            and class_obj.status == 1
            and not class_obj.end_date
            and attendance_marked
        )
        
        return {
            'center': {
                'id': center.id,
                'center_name': center.center_name,
                'latitude': float(center.latitude) if center.latitude else None,
                'longitude': float(center.longitude) if center.longitude else None,
                'village_name': center.village.name if center.village else None,
                'district_name': center.district.name if center.district else None,
                'teacher_name': teacher_name,
                'teacher_id': teacher_id,
            },
            'class_obj': {
                'id': class_obj.id if class_obj else None,
                'name': class_obj.name if class_obj else None,
                'started_date': to_ist_isoformat(class_obj.started_date) if class_obj and class_obj.started_date else None,
                'end_date': to_ist_isoformat(class_obj.end_date) if class_obj and class_obj.end_date else None,
                'status': class_obj.status if class_obj else None,
                'cancel_date': to_ist_isoformat(class_obj.cancel_date) if class_obj and class_obj.cancel_date else None,
            } if class_obj else None,
            'status_info': status_info,
            'filter_date': filter_date.isoformat() if filter_date else None,
            'attendance_marked': attendance_marked,
            'can_end': can_end,
        }

    def _get_class_logs_export_api(self, request):
        """Export all class logs data with current filters (no pagination)"""
        log_web_activity(
            request=request,
            action='EXPORT',
            module='ClassAttendanceLogs',
            data=dict(request.GET)
        )
        try:
            search = request.GET.get('search', '').strip().lower()
            filter_date = request.GET.get('date')
            center_id = request.GET.get('center_id')
            teacher_id = request.GET.get('teacher_id')
            regional_admin_id = request.GET.get('regional_admin_id')
            status_filter = request.GET.get('status')
            
            accessible_center_ids = get_user_accessible_center_ids(request)
            if accessible_center_ids is None:
                center_queryset = Center.objects.filter(status=True)
            else:
                center_queryset = Center.objects.filter(id__in=accessible_center_ids, status=True)
            
            if regional_admin_id:
                try:
                    center_queryset = center_queryset.filter(assigned_regional_admin=int(regional_admin_id))
                except (ValueError, TypeError):
                    pass
            
            if center_id:
                center_queryset = center_queryset.filter(id=center_id)
            
            if search:
                center_queryset = center_queryset.filter(center_name__icontains=search)
            
            center_queryset = center_queryset.select_related('district', 'village')
            
            class_queryset = ClassModel.objects.filter(
                center__in=center_queryset,
                active_status=True,
                status__in=[1, 2, 3]
            ).select_related(
                'center', 'center__district', 'center__village'
            ).prefetch_related('attendances')
            
            if teacher_id:
                class_queryset = class_queryset.filter(users_id=teacher_id)
            
            if filter_date:
                try:
                    filter_date_obj = datetime.strptime(filter_date, '%Y-%m-%d').date()
                except:
                    filter_date_obj = datetime.now().date()
            else:
                filter_date_obj = datetime.now().date()
            
            classes = list(class_queryset)
            centers = list(center_queryset)
            
            center_data = []
            
            for center in centers:
                center_all_classes = [c for c in classes if c.center_id == center.id]
                
                class_on_date = None
                for cls in center_all_classes:
                    if cls.started_date and cls.started_date.date() == filter_date_obj:
                        class_on_date = cls
                        break
                
                holiday = Holidays.objects.filter(
                    holiday_centers__center_id=center.id,
                    holiday_centers__status=True,
                    status=True,
                    start_date__date__lte=filter_date_obj,
                    end_date__date__gte=filter_date_obj
                ).first()
                
                cancelled_for_date = False
                if class_on_date and class_on_date.cancel_date and class_on_date.cancel_date.date() == filter_date_obj:
                    cancelled_for_date = True
                
                if holiday:
                    status_info = {'key': 'holiday', 'label': 'Holiday', 'present': 0, 'absent': 0, 'gross_hours': 0}
                elif cancelled_for_date:
                    status_info = {'key': 'cancelled', 'label': 'Cancelled', 'present': 0, 'absent': 0, 'gross_hours': 0}
                elif class_on_date:
                    status_info = self._get_status_info_for_date(class_on_date, filter_date_obj)
                else:
                    if filter_date_obj == datetime.now().date():
                        status_info = {'key': 'not_started', 'label': 'Class Not Started', 'present': 0, 'absent': 0, 'gross_hours': 0}
                    else:
                        status_info = {'key': 'no_class', 'label': 'Class Not Held', 'present': 0, 'absent': 0, 'gross_hours': 0}
                
                center_data.append({
                    'center': center,
                    'class_obj': class_on_date,
                    'status_info': status_info,
                    'filter_date': filter_date_obj
                })
            
            if status_filter:
                center_data = [cd for cd in center_data if cd['status_info']['key'] == status_filter]
            
            center_data.sort(key=lambda x: (x['class_obj'] is None, x['center'].center_name or ''))
            
            items = [self._serialize_center_log(cd) for cd in center_data]
            
            return JsonResponse({'results': items, 'count': len(items)})
        except Exception as e:
            import traceback
            traceback.print_exc()
            return JsonResponse({'detail': str(e)}, status=500)

    def _get_holidays_on_date_api(self, request):
        """Returns holidays (academic + center-specific) for a given date.
        Used for the Holiday card count and detail modal."""
        filter_date = request.GET.get('date')
        detail = request.GET.get('detail') == '1'
        
        if not filter_date:
            return JsonResponse({'count': 0, 'holidays': []})
        
        try:
            filter_date_obj = datetime.strptime(filter_date, '%Y-%m-%d').date()
        except:
            return JsonResponse({'count': 0, 'holidays': []})
        
        # Get accessible centers for the user
        accessible_center_ids = get_user_accessible_center_ids(request)
        if accessible_center_ids is None:
            # Super admin - all active centers
            center_queryset = Center.objects.filter(status=True)
        else:
            center_queryset = Center.objects.filter(id__in=accessible_center_ids, status=True)
        
        centers = list(center_queryset)
        total_active_centers = len(centers)
        
        # Get academic holidays (global) for this date
        academic_holidays = Holidays.objects.filter(
            academic_holiday=True,
            status=True,
            start_date__date__lte=filter_date_obj,
            end_date__date__gte=filter_date_obj
        )
        
        # Get center-specific holidays for accessible centers
        center_holidays = Holidays.objects.filter(
            holiday_centers__center__in=centers,
            holiday_centers__status=True,
            academic_holiday=False,
            status=True,
            start_date__date__lte=filter_date_obj,
            end_date__date__gte=filter_date_obj
        ).prefetch_related('holiday_centers__center').distinct()
        
        holidays_data = []
        
        # Process academic holidays (apply to all accessible centers)
        for h in academic_holidays:
            center_names = [c.center_name for c in centers]
            regional_admins = []
            for c in centers:
                if c.assigned_regional_admin:
                    ra_user = User.objects.filter(id=c.assigned_regional_admin).first()
                    if ra_user:
                        regional_admins.append(ra_user.name)
            regional_admins = list(set(regional_admins))  # deduplicate
            
            creator_name = None
            if h.created_by:
                try:
                    creator = User.objects.filter(id=h.created_by).first()
                    creator_name = creator.name if creator else None
                except:
                    pass
            
            holidays_data.append({
                'id': h.id,
                'name': h.name,
                'description': h.description,
                'type': 'academic',
                'center_names': center_names,
                'start_date': h.start_date.date().isoformat() if h.start_date else None,
                'end_date': h.end_date.date().isoformat() if h.end_date else None,
                'regional_admins': regional_admins,
                'teachers': [creator_name] if creator_name else [],
            })
        
        # Process center-specific holidays
        for h in center_holidays:
            center_names = [hc.center.center_name for hc in h.holiday_centers.all()]
            regional_admins = []
            for hc in h.holiday_centers.all():
                if hc.center.assigned_regional_admin:
                    ra_user = User.objects.filter(id=hc.center.assigned_regional_admin).first()
                    if ra_user:
                        regional_admins.append(ra_user.name)
            regional_admins = list(set(regional_admins))
            
            creator_name = None
            if h.created_by:
                try:
                    creator = User.objects.filter(id=h.created_by).first()
                    creator_name = creator.name if creator else None
                except:
                    pass
            
            holidays_data.append({
                'id': h.id,
                'name': h.name,
                'description': h.description,
                'type': 'center',
                'center_names': center_names,
                'start_date': h.start_date.date().isoformat() if h.start_date else None,
                'end_date': h.end_date.date().isoformat() if h.end_date else None,
                'regional_admins': regional_admins,
                'teachers': [creator_name] if creator_name else [],
            })
        
        # Count logic:
        # - Academic holiday = 1 per accessible center (but we show as 1 holiday entry)
        # - Center holiday = 1 per holiday-center combination
        # For the card count, we count unique holiday entries
        count = len(holidays_data)
        
        if detail:
            return JsonResponse({'count': count, 'holidays': holidays_data})
        return JsonResponse({'count': count})

    def _get_teacher_leaves_on_date_api(self, request):
        """Returns teacher leaves for a given date.
        Used for the Teacher Leave card count and detail modal."""
        filter_date = request.GET.get('date')
        detail = request.GET.get('detail') == '1'
        
        if not filter_date:
            return JsonResponse({'count': 0, 'leaves': []})
        
        try:
            filter_date_obj = datetime.strptime(filter_date, '%Y-%m-%d').date()
        except:
            return JsonResponse({'count': 0, 'leaves': []})
        
        # Get accessible centers for the user
        accessible_center_ids = get_user_accessible_center_ids(request)
        if accessible_center_ids is None:
            center_queryset = Center.objects.filter(status=True)
        else:
            center_queryset = Center.objects.filter(id__in=accessible_center_ids, status=True)
        
        # Get teacher leaves for accessible centers where the leave spans the filter date
        print("center_queryset", center_queryset)
        leaves_qs = TeacherLeaves.objects.filter(
            center__in=center_queryset,
            status=True,
            start_date__date__gte=filter_date_obj,
            end_date__date__lte=filter_date_obj
        ).select_related('center').order_by('-created_on')
        
        leaves_data = []
        for leave in leaves_qs:
            teacher_name = None
            if leave.created_by:
                try:
                    teacher = User.objects.filter(id=leave.created_by).first()
                    teacher_name = teacher.name if teacher else None
                except:
                    pass
            
            approved_by_name = None
            if leave.approved_by:
                approver = User.objects.filter(id=leave.approved_by).first()
                approved_by_name = approver.name if approver else None
            
            leaves_data.append({
                'id': leave.id,
                'teacher_name': teacher_name or 'Unknown',
                'center_name': leave.center.center_name if leave.center else 'Unknown',
                'name': leave.name,
                'description': leave.description,
                'start_date': leave.start_date.date().isoformat() if leave.start_date else None,
                'end_date': leave.end_date.date().isoformat() if leave.end_date else None,
                'approval_status': leave.approval_status,
                'continuous_days': leave.continuous_days or 0,
                'approved_by': approved_by_name,
            })
        
        count = len(leaves_data)
        
        if detail:
            return JsonResponse({'count': count, 'leaves': leaves_data})
        return JsonResponse({'count': count})


class SchoolDropDownView(LoginRequiredMixin, View):
    """API view for listing schools - used in dropdowns"""

    def get(self, request):
        try:
            
            queryset = School.objects.filter(status=True).order_by('school_name')
            
            schools_page = list(queryset.values('id', 'school_name'))
            
            items = [
                {'id': s['id'], 'name': s['school_name']}
                for s in schools_page
            ]
            
            return JsonResponse({
                'results': items,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class CenterDropDownView(LoginRequiredMixin, View):
    """API view for listing centers - used in dropdowns"""

    def get(self, request):
        try:
            # Get accessible center IDs for this user
            center_ids = get_user_accessible_center_ids(request)
            
            queryset = Center.objects.filter(status=True).select_related(
                'district', 'vidhan_sabha', 'panchayat', 'village'
            ).order_by('center_name')
            
            if center_ids is not None:
                queryset = queryset.filter(id__in=center_ids)
            
            # Filter by regional_admin_id if provided
            regional_admin_id = request.GET.get('regional_admin_id')
            if regional_admin_id:
                try:
                    queryset = queryset.filter(assigned_regional_admin=int(regional_admin_id))
                except (ValueError, TypeError):
                    pass
            
            centers = list(queryset.values(
                'id', 'center_name',
                'district__name', 'vidhan_sabha__name',
                'panchayat__name', 'village__name',
                'assigned_teachers', 'assigned_regional_admin'
            ))
            
            # Collect user IDs for batch fetch
            user_ids = set()
            for c in centers:
                if c['assigned_teachers']:
                    user_ids.add(c['assigned_teachers'])
                if c['assigned_regional_admin']:
                    user_ids.add(c['assigned_regional_admin'])
            
            # Batch fetch user names
            name_map = {}
            if user_ids:
                name_map = dict(User.objects.filter(id__in=user_ids).values_list('id', 'name'))
            
            items = [
                {'id': c['id'], 'name': c['center_name'],
                 'district_name': c['district__name'],
                 'vidhan_sabha_name': c['vidhan_sabha__name'],
                 'panchayat_name': c['panchayat__name'],
                 'village_name': c['village__name'],
                 'assigned_teacher_name': name_map.get(c['assigned_teachers']),
                 'assigned_regional_admin_name': name_map.get(c['assigned_regional_admin'])
                }
                for c in centers
            ]
            
            return JsonResponse({
                'results': items,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class DistrictDropDownView(LoginRequiredMixin, View):
    """API view for listing districts - used in dropdowns"""

    def get(self, request):
        try:
            # Get accessible district IDs for this user
            district_ids = get_user_accessible_district_ids(request)
            print("district_ids", district_ids)
            
            queryset = District.objects.filter(status=True)
            
            if district_ids is not None:
                # Regional Admin - filter by assigned districts
                queryset = queryset.filter(id__in=district_ids)
            
            queryset = queryset.order_by('name')
            
            districts = list(queryset.values('id', 'name'))
            
            items = [
                {'id': d['id'], 'name': d['name']}
                for d in districts
            ]
            
            return JsonResponse({
                'results': items,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class VidhanSabhaDropDownView(LoginRequiredMixin, View):
    """API view for listing vidhan sabhas - used in dropdowns"""

    def get(self, request):
        try:
            # Get accessible vidhan sabha IDs for this user
            vs_ids = get_user_accessible_vidhan_sabha_ids(request)
            
            queryset = VidhanSabha.objects.filter(status=True)
            
            if vs_ids is not None:
                # Regional Admin - filter by assigned vidhan sabhas
                queryset = queryset.filter(id__in=vs_ids)
            
            # Optional district filter for cascading dropdowns
            district_id = request.GET.get('district_id')
            if district_id:
                queryset = queryset.filter(district_id=district_id)
            
            queryset = queryset.order_by('name')
            
            vidhan_sabhas = list(queryset.values('id', 'name'))
            
            items = [
                {'id': v['id'], 'name': v['name']}
                for v in vidhan_sabhas
            ]
            
            return JsonResponse({
                'results': items,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class PanchayatDropDownView(LoginRequiredMixin, View):
    """API view for listing panchayats - used in dropdowns"""

    def get(self, request):
        try:
            # Get accessible panchayat IDs for this user
            panchayat_ids = get_user_accessible_panchayat_ids(request)
            
            queryset = Panchayat.objects.filter(status=True)
            
            if panchayat_ids is not None:
                # Regional Admin - filter by assigned panchayats
                queryset = queryset.filter(id__in=panchayat_ids)
            
            # Optional filters for cascading dropdowns (respect hierarchy)
            district_id = request.GET.get('district_id')
            if district_id:
                queryset = queryset.filter(district_id=district_id)
            
            vidhan_sabha_id = request.GET.get('vidhan_sabha_id')
            if vidhan_sabha_id:
                queryset = queryset.filter(vidhan_sabha_id=vidhan_sabha_id)
            
            queryset = queryset.order_by('name')
            
            panchayats = list(queryset.values('id', 'name'))
            
            items = [
                {'id': p['id'], 'name': p['name']}
                for p in panchayats
            ]
            
            return JsonResponse({
                'results': items,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class VillageDropDownView(LoginRequiredMixin, View):
    """API view for listing villages - used in dropdowns"""

    def get(self, request):
        try:
            # Get accessible village IDs for this user
            village_ids = get_user_accessible_village_ids(request)
            
            queryset = Village.objects.filter(status=True)
            
            if village_ids is not None:
                # Regional Admin - filter by assigned villages
                queryset = queryset.filter(id__in=village_ids)
            
            # Optional filters for cascading dropdowns (respect hierarchy)
            district_id = request.GET.get('district_id')
            if district_id:
                queryset = queryset.filter(district_id=district_id)
            
            vidhan_sabha_id = request.GET.get('vidhan_sabha_id')
            if vidhan_sabha_id:
                queryset = queryset.filter(vidhan_sabha_id=vidhan_sabha_id)
            
            panchayat_id = request.GET.get('panchayat_id')
            if panchayat_id:
                queryset = queryset.filter(panchayat_id=panchayat_id)
            
            queryset = queryset.order_by('name')
            
            villages = list(queryset.values('id', 'name'))
            
            items = [
                {'id': v['id'], 'name': v['name']}
                for v in villages
            ]
            
            return JsonResponse({
                'results': items,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class RegionalAdminDropDownView(LoginRequiredMixin, View):
    """API view for listing regional admins - used in dropdowns"""

    def get(self, request):
        try:
            # Get accessible center IDs for this user
            center_ids = get_user_accessible_center_ids(request)
            
            queryset = User.objects.filter(role__role_code='REGIONAL_ADMIN', status=True)
            
            if center_ids is not None:
                # Regional Admin - filter by assigned centers
                # CenterAssignUser has users_id (IntegerField) and center (FK with related_name=center_assign_users)
                assigned_user_ids = CenterAssignUser.objects.filter(
                    center_id__in=center_ids, status=True
                ).values_list('users_id', flat=True)
                queryset = queryset.filter(id__in=assigned_user_ids)
            
            queryset = queryset.order_by('name')
            
            regional_admins = list(queryset.values('id', 'name'))
            
            items = [
                {'id': ra['id'], 'name': ra['name']}
                for ra in regional_admins
            ]
            
            return JsonResponse({
                'results': items,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class TeacherDropDownView(LoginRequiredMixin, View):
    """API view for listing teachers - used in dropdowns"""

    def get(self, request):
        try:
            # Get accessible center IDs for this user
            center_ids = get_user_accessible_center_ids(request)
            
            queryset = User.objects.filter(role__role_code='TEACHER', status=True)
            
            # Filter by center_id if provided (for dependent dropdown)
            center_id = request.GET.get('center_id')
            if center_id:
                try:
                    assigned_user_ids = CenterAssignUser.objects.filter(
                        center_id=int(center_id), status=True
                    ).values_list('users_id', flat=True)
                    queryset = queryset.filter(id__in=assigned_user_ids)
                except (ValueError, TypeError):
                    pass
            elif center_ids is not None:
                # Regional Admin - filter by assigned centers
                assigned_user_ids = CenterAssignUser.objects.filter(
                    center_id__in=center_ids, status=True
                ).values_list('users_id', flat=True)
                queryset = queryset.filter(id__in=assigned_user_ids)
            
            queryset = queryset.order_by('name')
            
            teachers = list(queryset.values('id', 'name'))
            print("teachers", teachers)
            
            items = [
                {'id': t['id'], 'name': t['name']}
                for t in teachers
            ]
            
            return JsonResponse({
                'results': items,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class SchoolListView(LoginRequiredMixin, View):
    """School management page + API endpoints"""
    template_name = 'esswebapp/pages/students/school-list.html'
    
    def get(self, request):
        # Check if it's an AJAX request for JSON data
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return self._list_schools_api(request)
        
        # Render the HTML page
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def post(self, request):
        # Create new school
        return self._create_school(request)
    
    def put(self, request):
        # Update existing school
        return self._update_school(request)
    
    def delete(self, request):
        # Soft delete (set status=0)
        return self._delete_school(request)
    
    def _list_schools_api(self, request):
        """Return paginated schools as JSON for table, or single school if id provided"""
        try:
            
            # If id is provided, return single school
            school_id = request.GET.get('id')
            if school_id:
                try:
                    school = School.objects.filter(status=True).get(id=school_id)
                    return JsonResponse({
                        'id': school.id,
                        'schoolName': school.school_name,
                        'status': school.status,
                        'created_by': school.created_by,
                        'created_on': school.created_on.isoformat() if school.created_on else None,
                        'updated_by': school.updated_by,
                        'updated_on': school.updated_on.isoformat() if school.updated_on else None,
                    })
                except School.DoesNotExist:
                    return JsonResponse({'detail': 'School not found'}, status=404)
            
            # Otherwise return paginated list
            schools = School.objects.filter(status=True).order_by('-created_on')
            
            # Pagination params
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            
            if search:
                schools = schools.filter(
                    models.Q(school_name__icontains=search)
                )
            
            total = schools.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            items = []
            for s in schools[start:end]:
                items.append({
                    'id': s.id,
                    'schoolName': s.school_name,
                    'status': s.status,
                    'created_by': s.created_by,
                    'created_on': s.created_on.isoformat() if s.created_on else None,
                    'updated_by': s.updated_by,
                    'updated_on': s.updated_on.isoformat() if s.updated_on else None,
                })
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _create_school(self, request):
        log_web_activity(request, 'CREATE', 'School', data=json.loads(request.body) if request.body else {})
        try:
            data = json.loads(request.body)
            name = (data.get('name') or '').strip()
            
            if not name:
                return JsonResponse({'detail': 'School name is required'}, status=400)
            
            # Check if school with same name exists
            if School.objects.filter(school_name__iexact=name, status=True).exists():
                return JsonResponse({'detail': 'A school with this name already exists'}, status=400)
            
            # Get user ID from session
            user_id = request.web_user.get('user_id')
            
            school = School.objects.create(
                school_name=name,
                status=True,
                created_by=user_id,
                created_on=datetime.now(),
            )
            
            # Log activity
            log_web_activity(request, 'CREATE', 'School', record_id=school.id, record_name=school.school_name)
            
            return JsonResponse({
                'id': school.id,
                'schoolName': school.school_name,
                'status': school.status,
                'created_by': school.created_by,
                'created_on': school.created_on.isoformat() if school.created_on else None,
                'updated_by': school.updated_by,
                'updated_on': school.updated_on.isoformat() if school.updated_on else None,
            }, status=201)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _update_school(self, request):
        try:
            data = json.loads(request.body)
            school_id = data.get('id')
            name = (data.get('name') or '').strip()
            
            if not school_id or not name:
                return JsonResponse({'detail': 'School ID and name are required'}, status=400)
            
            school = School.objects.filter(id=school_id).first()
            if not school:
                return JsonResponse({'detail': 'School not found'}, status=404)
            
            # Check duplicate (excluding self)
            if School.objects.filter(school_name__iexact=name, status=True).exclude(id=school_id).exists():
                return JsonResponse({'detail': 'A school with this name already exists'}, status=400)
            
            # Get user ID from session
            user_id = request.web_user.get('user_id')
            
            school.school_name = name
            school.updated_by = user_id
            school.updated_on = datetime.now()
            school.save()
            
            # Log activity
            log_web_activity(request, 'UPDATE', 'School', record_id=school.id, record_name=school.school_name)
            
            return JsonResponse({
                'id': school.id,
                'schoolName': school.school_name,
                'status': school.status,
                'created_by': school.created_by,
                'created_on': school.created_on.isoformat() if school.created_on else None,
                'updated_by': school.updated_by,
                'updated_on': school.updated_on.isoformat() if school.updated_on else None,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _delete_school(self, request):
        try:
            data = json.loads(request.body)
            school_id = data.get('id')
            
            if not school_id:
                return JsonResponse({'detail': 'School ID is required'}, status=400)
            
            school = School.objects.filter(id=school_id).first()
            if not school:
                return JsonResponse({'detail': 'School not found'}, status=404)
            
            # Get user ID from session
            user_id = request.web_user.get('user_id')
            
            school.status = False
            school.updated_by = user_id
            school.updated_on = datetime.now()
            school.save()
            
            # Log activity
            log_web_activity(request, 'DELETE', 'School', record_id=school.id, record_name=school.school_name)
            
            return JsonResponse({'detail': 'School deleted successfully'})
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class ClassListView(LoginRequiredMixin, View):
    """API view for listing classes by centre - used in dropdowns"""
    
    def get(self, request):
        try:
            center_id = request.GET.get('center_id')
            if not center_id:
                return JsonResponse({'results': [], 'count': 0, 'page': 1, 'page_size': 1000, 'total_pages': 1})
            
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', 1000))
            
            queryset = ClassModel.objects.filter(
                center_id=center_id,
                active_status=True,
                status=1  # Active classes only
            ).order_by('name')
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            classes_page = list(queryset[start:end].values('id', 'name'))
            
            items = [
                {'id': c['id'], 'name': c['name']}
                for c in classes_page
            ]
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class StudentRegistrationView(PermissionRequiredMixin, View):
    """View for student registration page"""
    template_name = 'esswebapp/pages/students/student-registration.html'
    required_module = 'students'
    
    def get(self, request):
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})


class StudentsView(PermissionRequiredMixin, View):
    template_name = 'esswebapp/pages/students/student-list.html'
    required_module = 'students'
    
    def get(self, request):
        # Check if it's an AJAX request for JSON data
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            path = request.path
            if 'attendance-history' in path:
                return self._student_attendance_history_api(request)
            elif 'monthly-attendance' in path:
                return self._student_monthly_attendance_api(request)
            elif 'daily-attendance' in path:
                return self._student_daily_attendance_api(request)
            return self._list_students_api(request)
        
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})

    
    def post(self, request):
        try:
            data = json.loads(request.body)
            
            # Transform web app field names to model field names
            center_id = data.get('centreId')
            student_data = {
                'roll_number': int(data.get('rollNo')) if data.get('rollNo') else None,
                'enrollment_id': generate_student_enrollment_id(center_id) if center_id else str(uuid.uuid4()),
                'full_name': data.get('name') or data.get('full_name'),
                'age': data.get('age'),
                'gender': data.get('gender'),
                'date_of_birth': self._parse_date(data.get('dateOfBirth')),
                'joining_date': self._parse_datetime(data.get('joiningDate')),
                'grade': data.get('grade'),
                'father_name': data.get('fatherName'),
                'mother_name': data.get('motherName'),
                'father_mobile_number': data.get('fatherMobile'),
                'mother_mobile_number': data.get('motherMobile'),
                'father_occupation': data.get('fatherOccupation'),
                'mother_occupation': data.get('motherOccupation'),
                'phone_number': data.get('contactNumber'),
                'whats_app': data.get('whatsApp'),
                'full_address': data.get('address'),
                'email': data.get('email'),
                'category': data.get('category'),
                'bpl': (lambda v: v.lower() == 'true' or v == 'Yes' or v is True if isinstance(v, str) else bool(v))(data.get('bpl')),
                'school_id': data.get('schoolId'),
                'center_id': data.get('centreId'),
                'status': True,
                'district_id': data.get('district_id'),
                'vidhan_sabha_id': data.get('vidhan_sabha_id'),
                'panchayat_id': data.get('panchayat_id'),
                'village_id': data.get('village_id'),
                'created_by': request.web_user.get('user_id'),
                'created_on': datetime.now()
            }
            
            # Remove None values for optional fields
            student_data = {k: v for k, v in student_data.items() if v is not None}
            
            # Check for duplicate roll_number per center
            roll_number = student_data.get('roll_number')
            center_id = student_data.get('center_id')
            if roll_number and center_id:
                if Student.objects.filter(roll_number=roll_number, center_id=center_id, status=True).exists():
                    return JsonResponse({'detail': 'Roll number already exists for this centre'}, status=400)
            
            if not roll_number:
                # Nothing supplied: number the student from 1 inside its own scope
                # (district + vidhan sabha + panchayat + village + centre + class).
                student_data['roll_number'] = generate_student_roll_number(
                    district_id=student_data.get('district_id'),
                    vidhan_sabha_id=student_data.get('vidhan_sabha_id'),
                    panchayat_id=student_data.get('panchayat_id'),
                    village_id=student_data.get('village_id'),
                    center_id=student_data.get('center_id'),
                    grade=student_data.get('grade'),
                )
            
            # Handle profile image - decode base64 and save as file
            profile_image_data = data.get('image') or data.get('profile_image')
            if profile_image_data and isinstance(profile_image_data, str) and profile_image_data.startswith('data:image'):
                # Decode base64 and save as file
                try:
                    format, imgstr = profile_image_data.split(';base64,')
                    ext = format.split('/')[-1]
                    # Use shorter filename to fit in 50-char column
                    short_uuid = uuid.uuid4().hex[:8]
                    filename = f"p_{request.web_user.get('user_id')}_{short_uuid}.{ext}"
                    filepath = f"profile_pic/{filename}"
                    student_data['profile_image'] = default_storage.save(filepath, ContentFile(base64.b64decode(imgstr)))
                except Exception as e:
                    logger.warning(f"Failed to save profile image: {e}")
            
            # Create Student model directly
            student = Student.objects.create(**student_data)
            
            # Log activity
            log_web_activity(request, 'CREATE', 'Student', record_id=student.id, record_name=student.full_name)
            
            return JsonResponse({
                'status': True,
                'message': 'Student registered successfully',
                'data': self._serialize_student(student)
            }, status=201)
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def put(self, request):
        try:
            data = json.loads(request.body)
            # If status is provided with only id (status toggle)
            if 'status' in data or 'Status' in data:
                if len(data) <= 2 and ('id' in data or 'Id' in data or len(data) == 1):
                    return self._toggle_student_status(request)
        except:
            pass
        return self._update_student(request)
    
    def delete(self, request):
        return self._delete_student(request)
    
    def _get_students_queryset(self):
        """Get students with related data (including inactive)"""
        return get_user_accessible_students_queryset(self.request, include_inactive=True).select_related(
            'center', 'school', 'district', 'vidhan_sabha', 'panchayat', 'village'
        ).order_by('-created_on')
    
    def _get_user_names_map(self, user_ids):
        """Batch-fetch user names for the given ids."""
        ids = [i for i in set(user_ids) if i]
        if not ids:
            return {}
        return dict(User.objects.filter(id__in=ids).values_list('id', 'name'))
    
    def _get_student_school_map(self, student_ids):
        """Batch-fetch school names for student ids."""
        if not student_ids:
            return {}
        schools = School.objects.filter(id__in=student_ids, status=True).values_list('id', 'school_name')
        return dict(schools)
    

    def _list_classes_api(self, request):
        """Return list of classes for dropdown selection, filtered by center_id."""
        try:
            center_id = request.GET.get('center_id')
            if not center_id:
                return JsonResponse({'results': [], 'count': 0, 'page': 1, 'page_size': 1000, 'total_pages': 1})
            
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', 1000))
            
            queryset = ClassModel.objects.filter(
                center_id=center_id,
                active_status=True,
                status=1  # Active classes only
            ).order_by('name')
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            classes_page = list(queryset[start:end].values('id', 'name'))
            
            items = [
                {'id': c['id'], 'name': c['name']}
                for c in classes_page
            ]
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _format_date(self, date_val):
        """Format date value to ISO format string, handling both date objects and strings."""
        if not date_val:
            return None
        if hasattr(date_val, 'isoformat'):
            return date_val.isoformat()
        # Handle string dates (DD-MM-YYYY or YYYY-MM-DD)
        if isinstance(date_val, str):
            try:
                # Try DD-MM-YYYY
                if '-' in date_val and len(date_val) == 10:
                    parts = date_val.split('-')
                    if len(parts[0]) == 2:  # DD-MM-YYYY
                        return datetime.strptime(date_val, '%d-%m-%Y').date().isoformat()
                    elif len(parts[0]) == 4:  # YYYY-MM-DD
                        return date_val
            except:
                pass
        return str(date_val)
    
    def _list_students_api(self, request):
        try:
            student_id = request.GET.get('id')
            if student_id:
                try:
                    student = self._get_students_queryset().get(id=student_id)
                    # Fetch center and school names for single student
                    center_map = {}
                    school_map = {}
                    if student.center_id:
                        center = Center.objects.filter(id=student.center_id, status=True).values('id', 'center_name', 'assigned_teachers', 'assigned_regional_admin').first()
                        if center:
                            center_map[center['id']] = center['center_name']
                            # Get teacher and regional admin names
                            user_ids = []
                            if center['assigned_teachers']:
                                user_ids.append(center['assigned_teachers'])
                            if center['assigned_regional_admin']:
                                user_ids.append(center['assigned_regional_admin'])
                            name_map = self._get_user_names_map(user_ids)
                            student.center.assigned_teacher_name = name_map.get(center['assigned_teachers'])
                            student.center.assigned_regional_admin_name = name_map.get(center['assigned_regional_admin'])
                    if student.school_id:
                        school = School.objects.filter(id=student.school_id, status=True).values('id', 'school_name').first()
                        if school:
                            school_map[school['id']] = school['school_name']
                    return JsonResponse(self._serialize_student(student, center_map, school_map))
                except Student.DoesNotExist:
                    return JsonResponse({'detail': 'Student not found'}, status=404)
            
            queryset = self._get_students_queryset()
            
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', 20))
            search = request.GET.get('search', '').strip().lower()
            
            # Center filter (for centre detail page)
            center_id = request.GET.get('center_id')
            if center_id:
                queryset = queryset.filter(center_id=center_id)
            
            # Location filters
            district_id = request.GET.get('district_id')
            vidhan_sabha_id = request.GET.get('vidhan_sabha_id')
            panchayat_id = request.GET.get('panchayat_id')
            village_id = request.GET.get('village_id')
            
            if district_id:
                queryset = queryset.filter(district_id=district_id)
            if vidhan_sabha_id:
                queryset = queryset.filter(vidhan_sabha_id=vidhan_sabha_id)
            if panchayat_id:
                queryset = queryset.filter(panchayat_id=panchayat_id)
            if village_id:
                queryset = queryset.filter(village_id=village_id)
            
            if search:
                queryset = queryset.filter(
                    models.Q(full_name__icontains=search) |
                    models.Q(enrollment_id__icontains=search) |
                    models.Q(father_name__icontains=search) |
                    models.Q(phone_number__icontains=search)
                )
            
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            students_page = list(queryset[start:end])
            
            # Batch-fetch related display data
            center_ids = [s.center_id for s in students_page if s.center_id]
            school_ids = [s.school_id for s in students_page if s.school_id]
            
            centers = Center.objects.filter(id__in=center_ids, status=True).values('id', 'center_name')
            center_map = {c['id']: c['center_name'] for c in centers}
            
            schools = School.objects.filter(id__in=school_ids, status=True).values('id', 'school_name')
            school_map = {s['id']: s['school_name'] for s in schools}
            
            items = [
                self._serialize_student(s, center_map, school_map)
                for s in students_page
            ]
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _serialize_student(self, student, center_map=None, school_map=None):
        center_map = center_map or {}
        school_map = school_map or {}
        
        # Handle both Student model objects and dicts (from save_student helper)
        def get_val(obj, key, default=None):
            if isinstance(obj, dict):
                return obj.get(key, default)
            return getattr(obj, key, default)
        
        # Get center_id
        center_id = get_val(student, 'center_id') or get_val(student, 'CenterId')
        
        # Get student's own location names (from student's direct FKs)
        district_name = None
        vidhan_sabha_name = None
        panchayat_name = None
        village_name = None
        
        # Get center's location names (from center's FKs - more reliable as they're interconnected)
        center_district_name = None
        center_vidhan_sabha_name = None
        center_panchayat_name = None
        center_village_name = None
        center_address = None
        center_latitude = None
        center_longitude = None
        center_location_status = None
        center_teacher_name = None
        center_regional_admin_name = None
        
        if not isinstance(student, dict):
            # Student's direct location FKs
            district_name = student.district.name if student.district else None
            vidhan_sabha_name = student.vidhan_sabha.name if student.vidhan_sabha else None
            panchayat_name = student.panchayat.name if student.panchayat else None
            village_name = student.village.name if student.village else None
            
            # Center's location FKs (preferred - they're interconnected: District -> VS -> Panchayat -> Village)
            if student.center:
                center_district_name = student.center.district.name if student.center.district else None
                center_vidhan_sabha_name = student.center.vidhan_sabha.name if student.center.vidhan_sabha else None
                center_panchayat_name = student.center.panchayat.name if student.center.panchayat else None
                center_village_name = student.center.village.name if student.center.village else None
                center_address = student.center.address
                center_latitude = float(student.center.latitude) if student.center.latitude else None
                center_longitude = float(student.center.longitude) if student.center.longitude else None
                center_location_status = student.center.location_status
                # Center's assigned teacher and regional admin
                center_teacher_name = student.center.assigned_teacher_name if hasattr(student.center, 'assigned_teacher_name') else None
                center_regional_admin_name = student.center.assigned_regional_admin_name if hasattr(student.center, 'assigned_regional_admin_name') else None
        
        # Handle Bpl field - DB stores '0'/'1' as strings, convert to boolean
        bpl_raw = get_val(student, 'bpl') or get_val(student, 'Bpl')
        if isinstance(bpl_raw, str):
            bpl_val = bpl_raw.lower() in ('1', 'true', 'yes')
        else:
            bpl_val = bool(bpl_raw)
        
        return {
            'id': get_val(student, 'id') or get_val(student, 'Id'),
            'enrollment_id': get_val(student, 'enrollment_id') or get_val(student, 'EnrollmentId'),
            'roll_number': get_val(student, 'roll_number') or get_val(student, 'RollNumber'),
            'full_name': get_val(student, 'full_name') or get_val(student, 'FullName'),
            'mother_name': get_val(student, 'mother_name') or get_val(student, 'MotherName'),
            'father_name': get_val(student, 'father_name') or get_val(student, 'FatherName'),
            'age': get_val(student, 'age') or get_val(student, 'Age'),
            'gender': get_val(student, 'gender') or get_val(student, 'Gender'),
            'contact': get_val(student, 'phone_number') or get_val(student, 'PhoneNumber') or get_val(student, 'Contact'),
            'date_of_birth': self._format_date(get_val(student, 'date_of_birth') or get_val(student, 'DateOfBirth')),
            'email': get_val(student, 'email') or get_val(student, 'Email'),
            'remarks': get_val(student, 'remarks') or get_val(student, 'Remarks'),
            'grade': get_val(student, 'grade') or get_val(student, 'Grade'),
            'phone_number': get_val(student, 'phone_number') or get_val(student, 'PhoneNumber'),
            'image': (lambda p: f'/media/{p}' if p and not p.startswith('http') and not p.startswith('/media/') and not p.startswith('data:') else p)(get_val(student, 'profile_image') or get_val(student, 'ProfileImage')),
            'whatsapp': get_val(student, 'whats_app') or get_val(student, 'WhatsApp'),
            'full_address': get_val(student, 'full_address') or get_val(student, 'FullAddress'),
            'status': get_val(student, 'status') or get_val(student, 'Status'),
            'joining_date': self._format_date(get_val(student, 'joining_date') or get_val(student, 'JoiningDate')),
            'center_id': center_id,
            'center_name': center_map.get(center_id) if center_id else None,
            'center_address': center_address,
            'center_latitude': center_latitude,
            'center_longitude': center_longitude,
            'center_location_status': center_location_status,
            'center_teacher_name': center_teacher_name,
            'center_regional_admin_name': center_regional_admin_name,
            'teacher_name': None,
            'district_id': get_val(student, 'district_id') or get_val(student, 'DistrictId'),
            'vidhan_sabha_id': get_val(student, 'vidhan_sabha_id') or get_val(student, 'VidhanSabhaId'),
            'village_id': get_val(student, 'village_id') or get_val(student, 'VillageId'),
            'panchayat_id': get_val(student, 'panchayat_id') or get_val(student, 'PanchayatId'),
            # Student's direct location (may be empty)
            'district_name': district_name,
            'vidhan_sabha_name': vidhan_sabha_name,
            'panchayat_name': panchayat_name,
            'village_name': village_name,
            # Center's location (preferred - interconnected hierarchy)
            'center_district_name': center_district_name,
            'center_vidhan_sabha_name': center_vidhan_sabha_name,
            'center_panchayat_name': center_panchayat_name,
            'center_village_name': center_village_name,
            'father_mobile_number': get_val(student, 'father_mobile_number') or get_val(student, 'FatherMobileNumber'),
            'father_occupation': get_val(student, 'father_occupation') or get_val(student, 'FatherOccupation'),
            'mother_mobile_number': get_val(student, 'mother_mobile_number') or get_val(student, 'MotherMobileNumber'),
            'mother_occupation': get_val(student, 'mother_occupation') or get_val(student, 'MotherOccupation'),
            'category': get_val(student, 'category') or get_val(student, 'Category'),
            'bpl': bpl_val,
            'school_id': get_val(student, 'school_id') or get_val(student, 'SchoolId'),
            'school_name': school_map.get(get_val(student, 'school_id') or get_val(student, 'SchoolId')) if (get_val(student, 'school_id') or get_val(student, 'SchoolId')) else None,
            'active_class': get_val(student, 'grade') or get_val(student, 'Grade'),
            'active': get_val(student, 'status') or get_val(student, 'Status'),
            'status_display': 'Active' if (get_val(student, 'status') or get_val(student, 'Status')) else 'Inactive'
        }
    
    
    def _parse_date(self, date_str):
        """Parse date string in various formats to date object."""
        if not date_str:
            return None
        if hasattr(date_str, 'date'):
            return date_str.date()
        if isinstance(date_str, str):
            # Try multiple formats
            for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%d-%m-%y', '%d/%m/%y', '%Y-%m-%dT%H:%M:%S'):
                try:
                    return datetime.strptime(date_str, fmt).date()
                except ValueError:
                    continue
        return None
    
    def _parse_datetime(self, date_str):
        """Parse datetime string in various formats to datetime object."""
        if not date_str:
            return None
        if hasattr(date_str, 'hour'):
            return date_str
        if isinstance(date_str, str):
            for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M:%S.%f'):
                try:
                    return datetime.strptime(date_str, fmt)
                except ValueError:
                    continue
        return None
    
    def _update_student(self, request):
        try:
            data = json.loads(request.body)
            
            student_id = data.get('id') or data.get('Id')
            if not student_id:
                return JsonResponse({'detail': 'ID is required'}, status=400)
            
            # Get existing student
            try:
                student = Student.objects.get(id=student_id, status=True)
            except Student.DoesNotExist:
                return JsonResponse({'detail': 'Student not found'}, status=404)
            
            # Update fields if provided
            field_mapping = {
                'enrollment_id': 'rollNo',
                'roll_number': 'rollNo',
                'full_name': 'name',
                'age': 'age',
                'gender': 'gender',
                'date_of_birth': 'dateOfBirth',
                'joining_date': 'joiningDate',
                'grade': 'grade',
                'father_name': 'fatherName',
                'mother_name': 'motherName',
                'father_mobile_number': 'fatherMobile',
                'mother_mobile_number': 'motherMobile',
                'father_occupation': 'fatherOccupation',
                'mother_occupation': 'motherOccupation',
                'phone_number': 'contactNumber',
                'whats_app': 'whatsApp',
                'full_address': 'address',
                'email': 'email',
                'category': 'category',
                'bpl': 'bpl',
                'school_id': 'schoolId',
                'center_id': 'centreId',
                'profile_image': 'image',
                'district_id': 'district_id',
                'vidhan_sabha_id': 'vidhan_sabha_id',
                'panchayat_id': 'panchayat_id',
                'village_id': 'village_id',
            }
            
            # Check for duplicate roll_number per center (if roll_number is being updated)
            new_roll_number = data.get('rollNo')
            new_center_id = data.get('centreId') or student.center_id
            if new_roll_number and new_center_id and int(new_roll_number) != student.roll_number:
                if Student.objects.filter(roll_number=int(new_roll_number), center_id=new_center_id, status=True).exclude(id=student_id).exists():
                    return JsonResponse({'detail': 'Roll number already exists for this centre'}, status=400)
            
            # Handle profile image - decode base64 and save as file
            profile_image_data = data.get('image') or data.get('profile_image')
            if profile_image_data and isinstance(profile_image_data, str) and profile_image_data.startswith('data:image'):
                # Decode base64 and save as file
                try:
                    format, imgstr = profile_image_data.split(';base64,')
                    ext = format.split('/')[-1]
                    # Use shorter filename to fit in 50-char column
                    short_uuid = uuid.uuid4().hex[:8]
                    filename = f"p_{request.web_user.get('user_id')}_{short_uuid}.{ext}"
                    filepath = f"profile_pic/{filename}"
                    student.profile_image = default_storage.save(filepath, ContentFile(base64.b64decode(imgstr)))
                except Exception as e:
                    logger.warning(f"Failed to save profile image: {e}")
            
            original_center_id = student.center_id
            original_grade = student.grade
            
            for model_field, data_field in field_mapping.items():
                # Skip profile_image as it's handled above
                if model_field == 'profile_image':
                    continue
                if data_field in data and data[data_field] is not None:
                    value = data[data_field]
                    if model_field in ['age'] and value != '':
                        value = int(value)
                    elif model_field in ['roll_number'] and value != '':
                        value = int(value)
                    elif model_field in ['district_id', 'vidhan_sabha_id', 'panchayat_id', 'village_id', 'school_id', 'center_id'] and value != '':
                        value = int(value)
                    elif model_field == 'bpl':
                        if isinstance(value, str):
                            value = value.lower() == 'true' or value == 'Yes'
                        else:
                            value = bool(value)
                    elif model_field == 'email':
                        value = value if value else None
                    print("Updating field", model_field, "to value", value)
                    setattr(student, model_field, value)
            
            # Roll number upkeep: fill rows that never got one, and re-number when
            # the student moved to a different centre or class so the number stays
            # sequential from 1 within the new scope.
            if not student.roll_number or (
                    student.center_id != original_center_id or student.grade != original_grade):
                student.roll_number = generate_student_roll_number(
                    district_id=student.district_id,
                    vidhan_sabha_id=student.vidhan_sabha_id,
                    panchayat_id=student.panchayat_id,
                    village_id=student.village_id,
                    center_id=student.center_id,
                    grade=student.grade,
                    exclude_pk=student.id,
                )
            
            student.updated_by = request.web_user.get('user_id')
            student.updated_on = datetime.now()
            student.save()
            
            # Log activity
            log_web_activity(request, 'UPDATE', 'Student', record_id=student.id, record_name=student.full_name)
            
            return JsonResponse({
                'status': True,
                'message': 'Student updated successfully',
                'data': self._serialize_student(student)
            })
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _toggle_student_status(self, request):
        try:
            data = json.loads(request.body)
            student_id = data.get('Id') or data.get('id')
            status = data.get('Status') or data.get('status')
            print("student_id, status", student_id, status)
            
            if not student_id:
                return JsonResponse({'detail': 'Student ID is required'}, status=400)
            if status is None:
                return JsonResponse({'detail': 'Status is required'}, status=400)
            
            try:
                student = Student.objects.get(id=student_id)
            except Student.DoesNotExist:
                return JsonResponse({'detail': 'Student not found'}, status=404)
            
            student.status = bool(int(status))
            student.updated_by = request.web_user.get('user_id')
            student.updated_on = datetime.now()
            student.save()
            
            # Log activity
            action = 'ACTIVATE' if student.status else 'DEACTIVATE'
            log_web_activity(request, action, 'Student', record_id=student.id, record_name=student.full_name)
            
            return JsonResponse({
                'status': True,
                'message': f'Student {"activated" if student.status else "deactivated"} successfully',
                'data': self._serialize_student(student)
            })
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _delete_student(self, request):
        try:
            # Handle both query param and body
            student_id = request.GET.get('id')
            if not student_id:
                try:
                    data = json.loads(request.body)
                    student_id = data.get('id')
                except:
                    pass
            
            if not student_id:
                return JsonResponse({'detail': 'Student ID is required'}, status=400)
            
            try:
                student = Student.objects.get(id=student_id, status=True)
            except Student.DoesNotExist:
                return JsonResponse({'detail': 'Student not found'}, status=404)
            
            student.status = False
            student.updated_by = request.web_user.get('user_id')
            student.updated_on = datetime.now()
            student.save()
            
            # Log activity
            log_web_activity(request, 'DELETE', 'Student', record_id=student.id, record_name=student.full_name)
            
            return JsonResponse({'detail': 'Student deactivated successfully'})
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _student_attendance_history_api(self, request):
        """Get attendance history for a specific student"""
        try:
            student_id = request.GET.get('student_id')
            if not student_id:
                return JsonResponse({'detail': 'Student ID is required'}, status=400)
            
            start_date = request.GET.get('start_date')
            end_date = request.GET.get('end_date')
            
            history = get_student_attendance_history(student_id, start_date, end_date)
            
            return JsonResponse({
                'student_id': student_id,
                'history': [
                    {'date': r['date'].isoformat() if hasattr(r['date'], 'isoformat') else str(r['date']), 'status': r['status']}
                    for r in history
                ]
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _student_monthly_attendance_api(self, request):
        """Get monthly attendance summary for a specific student"""
        try:
            student_id = request.GET.get('student_id')
            year = request.GET.get('year')
            month = request.GET.get('month')
            
            if not student_id or not year or not month:
                return JsonResponse({'detail': 'Student ID, year, and month are required'}, status=400)
            
            summary = get_student_monthly_attendance(student_id, int(year), int(month))
            
            return JsonResponse({
                'student_id': student_id,
                'year': int(year),
                'month': int(month),
                'summary': summary
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _student_daily_attendance_api(self, request):
        """Get day-wise attendance for a specific student for a given month"""
        try:
            student_id = request.GET.get('student_id')
            year = request.GET.get('year')
            month = request.GET.get('month')
            
            if not student_id or not year or not month:
                return JsonResponse({'detail': 'Student ID, year, and month are required'}, status=400)
            
            daily = get_student_daily_attendance(student_id, int(year), int(month))
            
            return JsonResponse({
                'student_id': student_id,
                'year': int(year),
                'month': int(month),
                'daily': [
                    {'day': d['day'], 'date': d['date'].isoformat() if hasattr(d['date'], 'isoformat') else str(d['date']), 'status': d['status']}
                    for d in daily
                ]
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class UsersView(PermissionRequiredMixin, View):
    template_name = 'esswebapp/pages/users/super-admin.html'
    required_module = 'users'
    
    def get(self, request):
        # Only super admins can access users page
        if not request.web_user.get('is_super_admin'):
            return redirect('esswebapp:dashboard')
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})


class SuperAdminView(PermissionRequiredMixin, View):
    """Super Admin management page + API endpoints"""
    template_name = 'esswebapp/pages/users/super-admin.html'
    required_module = 'users'
    
    def get(self, request):
        # Check if it's an AJAX request for JSON data
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return self._list_super_admins_api(request)
        
        # Only super admins can access
        if not request.web_user.get('is_super_admin'):
            return redirect('esswebapp:dashboard')
        
        # Render the HTML page
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def post(self, request):
        # Create new super admin
        return self._create_super_admin(request)
    
    def put(self, request):
        # Update existing super admin
        return self._update_super_admin(request)
    
    def delete(self, request):
        # Soft delete (set status=0)
        return self._delete_super_admin(request)
    
    def _get_super_admins_queryset(self):
        """Get super admins from User model with SUPER_ADMIN role"""
        return User.objects.filter(status=True, role__role_code='SUPER_ADMIN').select_related('role').order_by('-created_on')
    
    def _list_super_admins_api(self, request):
        try:
            sa_id = request.GET.get('id')
            if sa_id:
                try:
                    user = self._get_super_admins_queryset().get(id=sa_id)
                    
                    # Get SuperAdmin profile if exists
                    try:
                        sa = SuperAdmin.objects.get(user=user, status=True)
                        sa_guid = sa.super_admin_guid_id
                        sa_created_by = sa.created_by
                        sa_created_on = sa.created_on
                        sa_updated_by = sa.updated_by
                        sa_updated_on = sa.updated_on
                    except SuperAdmin.DoesNotExist:
                        sa_guid = None
                        sa_created_by = user.created_by
                        sa_created_on = user.created_on
                        sa_updated_by = user.updated_by
                        sa_updated_on = user.updated_on
                    
                    return JsonResponse({
                        'id': user.id,
                        'super_admin_guid_id': sa_guid,
                        'user_id': user.id,
                        'name': user.name,
                        'email': user.email,
                        'phone_number': user.phone_number,
                        'whats_app': user.whats_app,
                        'picture': user.picture.url if user.picture else None,
                        'status': user.status,
                        'enrolment_roll_id': user.enrolment_roll_id,
                        'role_id': user.role_id,
                        'role_code': user.role.role_code if user.role else None,
                        'created_by': sa_created_by,
                        'created_on': sa_created_on.isoformat() if sa_created_on else None,
                        'updated_by': sa_updated_by,
                        'updated_on': sa_updated_on.isoformat() if sa_updated_on else None
                    })
                except User.DoesNotExist:
                    return JsonResponse({'detail': 'Super Admin not found'}, status=404)
            
            queryset = self._get_super_admins_queryset()
            
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', 50))
            search = request.GET.get('search', '').strip().lower()
            
            if search:
                queryset = queryset.filter(
                    models.Q(name__icontains=search) |
                    models.Q(email__icontains=search) |
                    models.Q(phone_number__icontains=search)
                )
            
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            items = []
            for user in queryset[start:end]:
                # Get SuperAdmin profile if exists
                try:
                    sa = SuperAdmin.objects.get(user=user, status=True)
                    sa_guid = sa.super_admin_guid_id
                    sa_created_by = sa.created_by
                    sa_created_on = sa.created_on
                    sa_updated_by = sa.updated_by
                    sa_updated_on = sa.updated_on
                except SuperAdmin.DoesNotExist:
                    sa_guid = None
                    sa_created_by = user.created_by
                    sa_created_on = user.created_on
                    sa_updated_by = user.updated_by
                    sa_updated_on = user.updated_on
                
                items.append({
                    'id': user.id,
                    'super_admin_guid_id': sa_guid,
                    'user_id': user.id,
                    'name': user.name,
                    'email': user.email,
                    'phone_number': user.phone_number,
                    'whats_app': user.whats_app,
                    'picture': user.picture.url if user.picture else None,
                    'status': user.status,
                    'enrolment_roll_id': user.enrolment_roll_id,
                    'role_id': user.role_id,
                    'role_code': user.role.role_code if user.role else None,
                    'created_by': sa_created_by,
                    'created_on': sa_created_on.isoformat() if sa_created_on else None,
                    'updated_by': sa_updated_by,
                    'updated_on': sa_updated_on.isoformat() if sa_updated_on else None
                })
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    @transaction.atomic
    def _create_super_admin(self, request):
        try:
            data = json.loads(request.body)
            
            name = (data.get('name') or '').strip()
            email = (data.get('email') or '').strip().lower()
            phone = (data.get('phone_number') or '').strip()
            whats_app = (data.get('whats_app') or '').strip()
            password = (data.get('password') or '').strip()
            enrolment_roll_id = (data.get('enrolment_roll_id') or '').strip()
            
            if not name:
                return JsonResponse({'detail': 'Name is required'}, status=400)
            if not password:
                return JsonResponse({'detail': 'Password is required'}, status=400)
            
            # Check for duplicates (email is optional now)
            if email and User.objects.filter(email=email).exists():
                return JsonResponse({'detail': 'Email already exists'}, status=400)
            if phone and User.objects.filter(phone_number=phone).exists():
                return JsonResponse({'detail': 'Phone number already exists'}, status=400)
            if enrolment_roll_id and User.objects.filter(enrolment_roll_id=enrolment_roll_id).exists():
                return JsonResponse({'detail': 'Enrolment roll ID already exists'}, status=400)
            
            # Get SUPER_ADMIN role
            super_admin_role = Role.objects.filter(role_code='SUPER_ADMIN', status=True).first()
            if not super_admin_role:
                return JsonResponse({'detail': 'SUPER_ADMIN role not configured'}, status=500)
            
            # Handle picture (base64 data URL)
            picture_data = (data.get('picture') or '').strip()
            picture_file = None
            if picture_data and picture_data.startswith('data:'):
                format, imgstr = picture_data.split(';base64,')
                ext = format.split('/')[-1]
                picture_file = ContentFile(base64.b64decode(imgstr), name=f'profile_{uuid.uuid4().hex[:8]}.{ext}')
            
            # Create user
            user = User.objects.create(
                name=name,
                email=email if email else None,
                phone_number=phone if phone else None,
                whats_app=whats_app if whats_app else None,
                password=hash_password(password),  
                enrolment_roll_id=enrolment_roll_id if enrolment_roll_id else None,
                role=super_admin_role,
                status=True,
                created_by=request.web_user.get('user_id'),
                created_on=datetime.now()
            )
            
            # Log activity
            log_web_activity(request, 'CREATE', 'SuperAdmin', record_id=user.id, record_name=user.name)
            
            # Save picture if provided
            if picture_file:
                user.picture.save(picture_file.name, picture_file, save=True)
            
            # Create SuperAdmin profile
            sa = SuperAdmin.objects.create(
                super_admin_guid_id=str(uuid.uuid4()),
                user=user,
                status=True,
                created_by=request.web_user.get('user_id'),
                created_on=datetime.now()
            )
            
            return JsonResponse({
                'id': user.id,  # Use user.id as the main ID
                'super_admin_guid_id': sa.super_admin_guid_id,
                'user_id': user.id,
                'name': user.name,
                'email': user.email,
                'phone_number': user.phone_number,
                'whats_app': user.whats_app,
                'status': user.status,
                'enrolment_roll_id': user.enrolment_roll_id,
                'role_code': user.role.role_code,
                'created_by': sa.created_by,
                'created_on': sa.created_on.isoformat() if sa.created_on else None,
                'message': 'Super Admin created successfully'
            }, status=201)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    @transaction.atomic
    def _update_super_admin(self, request):
        try:
            data = json.loads(request.body)
            user_id = data.get('id')  # This is now user_id
            
            if not user_id:
                return JsonResponse({'detail': 'ID is required'}, status=400)
            
            try:
                user = User.objects.get(id=user_id, role__role_code='SUPER_ADMIN', status=True)
                sa = SuperAdmin.objects.get(user=user, status=True)
            except (User.DoesNotExist, SuperAdmin.DoesNotExist):
                return JsonResponse({'detail': 'Super Admin not found'}, status=404)
            
            name = (data.get('name') or '').strip()
            email = (data.get('email') or '').strip().lower()
            phone = (data.get('phone_number') or '').strip()
            whats_app = (data.get('whats_app') or '').strip()
            enrolment_roll_id = (data.get('enrolment_roll_id') or '').strip()
            password = (data.get('password') or '').strip()  # Optional password update
            
            if not name:
                return JsonResponse({'detail': 'Name is required'}, status=400)
            
            # Check for duplicates (excluding current user; email optional now)
            if email and User.objects.filter(email=email).exclude(id=user_id).exists():
                return JsonResponse({'detail': 'Email already exists'}, status=400)
            if phone and User.objects.filter(phone_number=phone).exclude(id=user_id).exists():
                return JsonResponse({'detail': 'Phone number already exists'}, status=400)
            if enrolment_roll_id and User.objects.filter(enrolment_roll_id=enrolment_roll_id).exclude(id=user_id).exists():
                return JsonResponse({'detail': 'Enrolment roll ID already exists'}, status=400)
            
            # Update user
            user.name = name
            user.email = email if email else None
            user.phone_number = phone if phone else None
            user.whats_app = whats_app if whats_app else None
            if enrolment_roll_id:
                user.enrolment_roll_id = enrolment_roll_id
            
            # Update password only if provided and not blank
            if password:
                user.password = hash_password(password)
            
            # Handle picture (base64 data URL)
            picture_data = (data.get('picture') or '').strip()
            if picture_data and picture_data.startswith('data:'):
                format, imgstr = picture_data.split(';base64,')
                ext = format.split('/')[-1]
                picture_file = ContentFile(base64.b64decode(imgstr), name=f'profile_{uuid.uuid4().hex[:8]}.{ext}')
                user.picture.save(picture_file.name, picture_file, save=False)
            
            user.updated_by = request.web_user.get('user_id')
            user.updated_on = datetime.now()
            user.save()
            
            # Update super admin
            sa.updated_by = request.web_user.get('user_id')
            sa.updated_on = datetime.now()
            sa.save()
            
            # Log activity
            log_web_activity(request, 'UPDATE', 'SuperAdmin', record_id=user.id, record_name=user.name)
            
            return JsonResponse({
                'id': user.id,  # Use user.id as the main ID
                'super_admin_guid_id': sa.super_admin_guid_id,
                'user_id': user.id,
                'name': user.name,
                'email': user.email,
                'phone_number': user.phone_number,
                'whats_app': user.whats_app,
                'status': user.status,
                'enrolment_roll_id': user.enrolment_roll_id,
                'role_code': user.role.role_code if user.role else None,
                'message': 'Super Admin updated successfully'
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _delete_super_admin(self, request):
        try:
            data = json.loads(request.body)
            user_id = data.get('id')  # This is now user_id
            
            if not user_id:
                return JsonResponse({'detail': 'ID is required'}, status=400)
            
            try:
                user = User.objects.get(id=user_id, role__role_code='SUPER_ADMIN')
                sa = SuperAdmin.objects.get(user=user)
            except (User.DoesNotExist, SuperAdmin.DoesNotExist):
                return JsonResponse({'detail': 'Super Admin not found'}, status=404)
            
            # Soft delete - set status to False
            sa.status = False
            sa.updated_by = request.web_user.get('user_id')
            sa.updated_on = datetime.now()
            sa.save()
            
            # Also deactivate user
            user.status = False
            user.updated_by = request.web_user.get('user_id')
            user.updated_on = datetime.now()
            user.save()
            
            # Log activity
            log_web_activity(request, 'DELETE', 'SuperAdmin', record_id=user.id, record_name=user.name)
            
            return JsonResponse({'message': 'Super Admin deactivated successfully'})
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class RegionalAdminView(PermissionRequiredMixin, View):
    """Regional Admin management page + API endpoints"""
    template_name = 'esswebapp/pages/users/regional-admin.html'
    required_module = 'users'
    
    def get(self, request):
        # Check if it's an AJAX request for JSON data
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return self._list_regional_admins_api(request)
        
        # Only super admins can access
        if not request.web_user.get('is_super_admin'):
            return redirect('esswebapp:dashboard')
        
        # Render the HTML page
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def post(self, request):
        # Create new regional admin
        return self._create_regional_admin(request)
    
    def put(self, request):
        # Update existing regional admin
        return self._update_regional_admin(request)
    
    def delete(self, request):
        # Soft delete (set status=0)
        return self._delete_regional_admin(request)
    
    def _get_regional_admins_queryset(self):
        """Get regional admins from User model with REGIONAL_ADMIN role"""
        return User.objects.filter(status=True, role__role_code='REGIONAL_ADMIN').select_related('role').order_by('-created_on')
    
    def _list_regional_admins_api(self, request):
        try:
            ra_id = request.GET.get('id')
            print("ra_id", ra_id)
            if ra_id:
                try:
                    user = self._get_regional_admins_queryset().get(id=ra_id)
                    
                    # Get RegionalAdmin profile if exists
                    try:
                        ra = RegionalAdmin.objects.select_related('district', 'village').get(user=user, status=True)
                        print("ra", ra)
                        ra_guid = ra.regional_admin_guid_id
                        ra_district = ra.district_id
                        ra_district_name = ra.district.name if ra.district else None
                        ra_vs_rows = list(RegionalAdminVidhanSabha.objects.filter(
                            regional_admin=ra, status=True, vidhan_sabha__isnull=False
                        ).select_related('vidhan_sabha').order_by('id'))
                        ra_vidhan_sabha_ids = [r.vidhan_sabha_id for r in ra_vs_rows]
                        ra_vidhan_sabha_names = [
                            r.vidhan_sabha_name or (r.vidhan_sabha.name if r.vidhan_sabha else None)
                            for r in ra_vs_rows
                        ]
                        # single fields = first assignment (backward compatibility)
                        ra_vidhan_sabha = ra_vidhan_sabha_ids[0] if ra_vidhan_sabha_ids else None
                        ra_vidhan_sabha_name = ra_vidhan_sabha_names[0] if ra_vidhan_sabha_names else None
                        ra_panchayat_rows = list(RegionalAdminPanchayat.objects.filter(
                            regional_admin=ra, status=True, panchayat__isnull=False
                        ).select_related('panchayat').order_by('id'))
                        ra_panchayat_ids = [r.panchayat_id for r in ra_panchayat_rows]
                        ra_panchayat_names = [
                            r.panchayat_name or (r.panchayat.name if r.panchayat else None)
                            for r in ra_panchayat_rows
                        ]
                        # single fields kept for backward compatibility (first assignment)
                        ra_panchayat = ra_panchayat_ids[0] if ra_panchayat_ids else None
                        ra_panchayat_name = ra_panchayat_names[0] if ra_panchayat_names else None
                        ra_village = ra.village_id
                        ra_village_name = ra.village.name if ra.village else None
                        ra_age = ra.age
                        ra_gender = ra.gender
                        ra_dob = ra.date_of_birth
                        ra_contact = ra.contact
                        ra_address = ra.full_address
                        ra_education = ra.education
                        ra_guardian_name = ra.guardian_name
                        ra_guardian_number = ra.guardian_number
                        ra_created_by = ra.created_by
                        ra_created_on = ra.created_on
                        ra_updated_by = ra.updated_by
                        ra_updated_on = ra.updated_on
                        ra_enrollment_date = ra.enrollment_date
                    except RegionalAdmin.DoesNotExist:
                        ra_guid = None
                        ra_district = None
                        ra_district_name = None
                        ra_vidhan_sabha = None
                        ra_vidhan_sabha_name = None
                        ra_vidhan_sabha_ids = []
                        ra_vidhan_sabha_names = []
                        ra_panchayat = None
                        ra_panchayat_name = None
                        ra_panchayat_ids = []
                        ra_panchayat_names = []
                        ra_village = None
                        ra_village_name = None
                        ra_age = None
                        ra_gender = None
                        ra_dob = None
                        ra_contact = None
                        ra_address = None
                        ra_education = None
                        ra_guardian_name = None
                        ra_guardian_number = None
                        ra_created_by = user.created_by
                        ra_created_on = user.created_on
                        ra_updated_by = user.updated_by
                        ra_updated_on = user.updated_on
                    
                    return JsonResponse({
                        'id': user.id,
                        'regional_admin_guid_id': ra_guid,
                        'user_id': user.id,
                        'name': user.name,
                        'email': user.email,
                        'phone_number': user.phone_number,
                        'whats_app': user.whats_app,
                        'picture': user.picture.url if user.picture else None,
                        'status': user.status,
                        'enrolment_roll_id': user.enrolment_roll_id,
                        'role_id': user.role_id,
                        'role_code': user.role.role_code if user.role else None,
                        'district_id': ra_district,
                        'district_name': ra_district_name,
                        'vidhan_sabha_id': ra_vidhan_sabha,
                        'vidhan_sabha_name': ra_vidhan_sabha_name,
                        'vidhan_sabha_ids': ra_vidhan_sabha_ids,
                        'vidhan_sabha_names': ra_vidhan_sabha_names,
                        'panchayat_id': ra_panchayat,
                        'panchayat_name': ra_panchayat_name,
                        'panchayat_ids': ra_panchayat_ids,
                        'panchayat_names': ra_panchayat_names,
                        'village_id': ra_village,
                        'village_name': ra_village_name,
                        'age': ra_age,
                        'gender': ra_gender,
                        'date_of_birth': ra_dob,
                        'contact': ra_contact,
                        'full_address': ra_address,
                        'education': ra_education,
                        'guardian_name': ra_guardian_name,
                        'guardian_number': ra_guardian_number,
                        'created_by': ra_created_by,
                        'created_on': ra_created_on.isoformat() if ra_created_on else None,
                        'updated_by': ra_updated_by,
                        'updated_on': ra_updated_on.isoformat() if ra_updated_on else None,
                        'enrollment_date': ra_enrollment_date if ra_enrollment_date else None
                    })
                except User.DoesNotExist:
                    return JsonResponse({'detail': 'Regional Admin not found'}, status=404)
            
            queryset = self._get_regional_admins_queryset()
            
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            
            if search:
                queryset = queryset.filter(
                    models.Q(name__icontains=search) |
                    models.Q(email__icontains=search) |
                    models.Q(phone_number__icontains=search)
                )
            
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            items = []
            for user in queryset[start:end]:
                # Get RegionalAdmin profile if exists
                try:
                    ra = RegionalAdmin.objects.select_related('district', 'village').get(user=user, status=True)
                    ra_guid = ra.regional_admin_guid_id
                    ra_district = ra.district_id
                    ra_district_name = ra.district.name if ra.district else None
                    ra_vs_rows = list(RegionalAdminVidhanSabha.objects.filter(
                        regional_admin=ra, status=True, vidhan_sabha__isnull=False
                    ).select_related('vidhan_sabha').order_by('id'))
                    ra_vidhan_sabha_ids = [r.vidhan_sabha_id for r in ra_vs_rows]
                    ra_vidhan_sabha_names = [
                        r.vidhan_sabha_name or (r.vidhan_sabha.name if r.vidhan_sabha else None)
                        for r in ra_vs_rows
                    ]
                    # single fields = first assignment (backward compatibility)
                    ra_vidhan_sabha = ra_vidhan_sabha_ids[0] if ra_vidhan_sabha_ids else None
                    ra_vidhan_sabha_name = ra_vidhan_sabha_names[0] if ra_vidhan_sabha_names else None
                    ra_panchayat_rows = list(RegionalAdminPanchayat.objects.filter(
                        regional_admin=ra, status=True, panchayat__isnull=False
                    ).select_related('panchayat').order_by('id'))
                    ra_panchayat_ids = [r.panchayat_id for r in ra_panchayat_rows]
                    ra_panchayat_names = [
                        r.panchayat_name or (r.panchayat.name if r.panchayat else None)
                        for r in ra_panchayat_rows
                    ]
                    # single fields kept for backward compatibility (first assignment)
                    ra_panchayat = ra_panchayat_ids[0] if ra_panchayat_ids else None
                    ra_panchayat_name = ra_panchayat_names[0] if ra_panchayat_names else None
                    ra_village = ra.village_id
                    ra_village_name = ra.village.name if ra.village else None
                    ra_age = ra.age
                    ra_gender = ra.gender
                    ra_dob = ra.date_of_birth
                    ra_contact = ra.contact
                    ra_address = ra.full_address
                    ra_education = ra.education
                    ra_guardian_name = ra.guardian_name
                    ra_guardian_number = ra.guardian_number
                    ra_created_by = ra.created_by
                    ra_created_on = ra.created_on
                    ra_updated_by = ra.updated_by
                    ra_updated_on = ra.updated_on
                except RegionalAdmin.DoesNotExist:
                    ra_guid = None
                    ra_district = None
                    ra_district_name = None
                    ra_vidhan_sabha = None
                    ra_vidhan_sabha_name = None
                    ra_vidhan_sabha_ids = []
                    ra_vidhan_sabha_names = []
                    ra_panchayat = None
                    ra_panchayat_name = None
                    ra_panchayat_ids = []
                    ra_panchayat_names = []
                    ra_village = None
                    ra_village_name = None
                    ra_age = None
                    ra_gender = None
                    ra_dob = None
                    ra_contact = None
                    ra_address = None
                    ra_education = None
                    ra_guardian_name = None
                    ra_guardian_number = None
                    ra_created_by = user.created_by
                    ra_created_on = user.created_on
                    ra_updated_by = user.updated_by
                    ra_updated_on = user.updated_on
                
                items.append({
                    'id': user.id,
                    'regional_admin_guid_id': ra_guid,
                    'user_id': user.id,
                    'name': user.name,
                    'email': user.email,
                    'phone_number': user.phone_number,
                    'whats_app': user.whats_app,
                    'picture': user.picture.url if user.picture else None,
                    'status': user.status,
                    'enrolment_roll_id': user.enrolment_roll_id,
                    'role_id': user.role_id,
                    'role_code': user.role.role_code if user.role else None,
                    'district_id': ra_district,
                    'district_name': ra_district_name,
                    'vidhan_sabha_id': ra_vidhan_sabha,
                    'vidhan_sabha_name': ra_vidhan_sabha_name,
                    'vidhan_sabha_ids': ra_vidhan_sabha_ids,
                    'vidhan_sabha_names': ra_vidhan_sabha_names,
                    'panchayat_id': ra_panchayat,
                    'panchayat_name': ra_panchayat_name,
                    'panchayat_ids': ra_panchayat_ids,
                    'panchayat_names': ra_panchayat_names,
                    'village_id': ra_village,
                    'village_name': ra_village_name,
                    'age': ra_age,
                    'gender': ra_gender,
                    'date_of_birth': ra_dob,
                    'contact': ra_contact,
                    'full_address': ra_address,
                    'education': ra_education,
                    'guardian_name': ra_guardian_name,
                    'guardian_number': ra_guardian_number,
                    'created_by': ra_created_by,
                    'created_on': ra_created_on.isoformat() if ra_created_on else None,
                    'updated_by': ra_updated_by,
                    'updated_on': ra_updated_on.isoformat() if ra_updated_on else None
                })
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _create_regional_admin(self, request):
        """
        Thin wrapper: the work itself runs inside a transaction that is committed or
        rolled back HERE, outside the exception handler. Without this, a statement
        that fails mid-transaction leaves the connection marked for rollback and the
        handler reports Django's secondary "An error occurred in the current
        transaction..." instead of the actual cause.
        """
        try:
            with transaction.atomic():
                return self._create_regional_admin_tx(request)
        except Exception as e:
            logger.exception('RegionalAdmin create failed')
            return JsonResponse({'detail': str(e)}, status=500)

    @transaction.atomic
    def _create_regional_admin_tx(self, request):
        try:
            data = json.loads(request.body)
            print("data", data)
            
            name = (data.get('name') or '').strip()
            email = (data.get('email') or '').strip().lower()
            phone = (data.get('phone_number') or '').strip()
            whats_app = (data.get('whats_app') or '').strip()
            password = (data.get('password') or '').strip()
            enrolment_roll_id = (data.get('enrolment_roll_id') or '').strip()
            # Users.EnrolmentRollId must not stay NULL: fall back to the same
            # RA-DIRECT-NNN series that generate_mysql_import.py writes for imported RAs.
            if not enrolment_roll_id:
                enrolment_roll_id = generate_ra_enrolment_roll_id()
            district_id = data.get('district_id')
            # Multi-select: accept vidhan_sabha_ids[] / panchayat_ids[] (legacy single ids still accepted)
            vidhan_sabha_ids = self._normalize_id_list(
                data.get('vidhan_sabha_ids') or data.get('vidhan_sabha_id')
            )
            panchayat_ids = self._normalize_id_list(
                data.get('panchayat_ids') or data.get('panchayat_id')
            )
            village_id = data.get('village_id')
            age = data.get('age')
            gender = (data.get('gender') or '').strip()
            date_of_birth = (data.get('date_of_birth') or '').strip()
            contact = (data.get('contact') or '').strip()
            full_address = (data.get('full_address') or '').strip()
            education = (data.get('education') or '').strip()
            guardian_name = (data.get('guardian_name') or '').strip()
            guardian_number = (data.get('guardian_number') or '').strip()
            enrollment_date_raw = data.get('enrollment_date')
            enrollment_date = enrollment_date_raw if enrollment_date_raw else None
            
            if not name:
                return JsonResponse({'detail': 'Name is required'}, status=400)
            if not password:
                return JsonResponse({'detail': 'Password is required'}, status=400)
            
            # Check for duplicates (email is optional now)
            if email and User.objects.filter(email=email).exists():
                return JsonResponse({'detail': 'Email already exists'}, status=400)
            if phone and User.objects.filter(phone_number=phone).exists():
                return JsonResponse({'detail': 'Phone number already exists'}, status=400)
            if enrolment_roll_id and User.objects.filter(enrolment_roll_id=enrolment_roll_id).exists():
                return JsonResponse({'detail': 'Enrolment roll ID already exists'}, status=400)
            
            # Get REGIONAL_ADMIN role
            regional_admin_role = Role.objects.filter(role_code='REGIONAL_ADMIN', status=True).first()
            if not regional_admin_role:
                return JsonResponse({'detail': 'REGIONAL_ADMIN role not configured'}, status=500)
            
            # Handle picture (base64 data URL)
            picture_data = (data.get('picture') or '').strip()
            picture_file = None
            if picture_data and picture_data.startswith('data:'):
                format, imgstr = picture_data.split(';base64,')
                ext = format.split('/')[-1]
                picture_file = ContentFile(base64.b64decode(imgstr), name=f'profile_{uuid.uuid4().hex[:8]}.{ext}')
            
            # Create user
            user = User.objects.create(
                name=name,
                email=email if email else None,
                phone_number=phone if phone else None,
                whats_app=whats_app if whats_app else None,
                password=hash_password(password),  
                enrolment_roll_id=enrolment_roll_id if enrolment_roll_id else None,
                role=regional_admin_role,
                status=True,
                created_by=request.web_user.get('user_id'),
                created_on=datetime.now()
            )
            
            # Log activity
            log_web_activity(request, 'CREATE', 'RegionalAdmin', record_id=user.id, record_name=user.name)
            
            # Save picture if provided
            if picture_file:
                user.picture.save(picture_file.name, picture_file, save=True)
                
            print("ra user", user)
            
            # Create RegionalAdmin profile
            ra = RegionalAdmin.objects.create(
                regional_admin_guid_id=str(uuid.uuid4()),
                user=user,
                district_id=district_id if district_id else None,
                # VidhanSabhaId/PanchayatId single FKs removed - assignments live in
                # RegionalAdminVidhanSabha / RegionalAdminPanchayat
                village_id=village_id if village_id else None,
                age=age if age else None,
                gender=gender if gender else None,
                date_of_birth=date_of_birth if date_of_birth else None,
                contact=contact if contact else None,
                full_address=full_address if full_address else None,
                education=education if education else None,
                guardian_name=guardian_name if guardian_name else None,
                guardian_number=guardian_number if guardian_number else None,
                status=True,
                enrollment_date=enrollment_date,
                created_by=request.web_user.get('user_id'),
                created_on=datetime.now()
            )
            print("ra", ra)

            # Save all vidhan sabha + panchayat assignments
            self._save_ra_vidhan_sabhas(ra, vidhan_sabha_ids, request.web_user.get('user_id'))
            self._save_ra_panchayats(ra, panchayat_ids, request.web_user.get('user_id'))

            return JsonResponse({
                'id': user.id,
                'regional_admin_guid_id': ra.regional_admin_guid_id,
                'user_id': user.id,
                'name': user.name,
                'email': user.email,
                'phone_number': user.phone_number,
                'whats_app': user.whats_app,
                'status': user.status,
                'enrolment_roll_id': user.enrolment_roll_id,
                'role_code': user.role.role_code,
                'district_id': ra.district_id,
                'vidhan_sabha_id': vidhan_sabha_ids[0] if vidhan_sabha_ids else None,
                'vidhan_sabha_ids': vidhan_sabha_ids,
                'panchayat_ids': panchayat_ids,
                'village_id': ra.village_id,
                'message': 'Regional Admin created successfully'
            }, status=201)
        except Exception as e:
            # Re-raise instead of returning JSON: the caller's transaction.atomic()
            # must roll back. Swallowing here used to COMMIT the half-written row
            # (Users record with no RegionalAdmin profile / assignments).
            raise

    
    def _update_regional_admin(self, request):
        """See _create_regional_admin: transaction boundary sits outside the handler."""
        try:
            with transaction.atomic():
                return self._update_regional_admin_tx(request)
        except Exception as e:
            logger.exception('RegionalAdmin update failed')
            return JsonResponse({'detail': str(e)}, status=500)

    @transaction.atomic
    def _update_regional_admin_tx(self, request):
        try:
            data = json.loads(request.body)
            user_id = data.get('id')  # This is now user_id
            
            if not user_id:
                return JsonResponse({'detail': 'ID is required'}, status=400)
            
            try:
                user = User.objects.get(id=user_id, role__role_code='REGIONAL_ADMIN', status=True)
                ra = RegionalAdmin.objects.get(user=user, status=True)
            except (User.DoesNotExist, RegionalAdmin.DoesNotExist):
                return JsonResponse({'detail': 'Regional Admin not found'}, status=404)

            if not user.enrolment_roll_id:
                # backfill rows that were created before the roll id was populated
                user.enrolment_roll_id = generate_ra_enrolment_roll_id()
            
            name = (data.get('name') or '').strip()
            email = (data.get('email') or '').strip().lower()
            phone = (data.get('phone_number') or '').strip()
            whats_app = (data.get('whats_app') or '').strip()
            enrolment_roll_id = (data.get('enrolment_roll_id') or '').strip()
            district_id = data.get('district_id')
            # Multi-select: accept vidhan_sabha_ids[] / panchayat_ids[] (legacy single ids still accepted)
            vidhan_sabha_ids = self._normalize_id_list(
                data.get('vidhan_sabha_ids') or data.get('vidhan_sabha_id')
            )
            panchayat_ids = self._normalize_id_list(
                data.get('panchayat_ids') or data.get('panchayat_id')
            )
            village_id = data.get('village_id')
            age = data.get('age')
            gender = (data.get('gender') or '').strip()
            date_of_birth = (data.get('date_of_birth') or '').strip()
            contact = (data.get('contact') or '').strip()
            full_address = (data.get('full_address') or '').strip()
            education = (data.get('education') or '').strip()
            guardian_name = (data.get('guardian_name') or '').strip()
            guardian_number = (data.get('guardian_number') or '').strip()
            password = (data.get('password') or '').strip()  # Optional password update
            
            if not name:
                return JsonResponse({'detail': 'Name is required'}, status=400)
            
            # Check for duplicates (excluding current user; email optional now)
            if email and User.objects.filter(email=email).exclude(id=user_id).exists():
                return JsonResponse({'detail': 'Email already exists'}, status=400)
            if phone and User.objects.filter(phone_number=phone).exclude(id=user_id).exists():
                return JsonResponse({'detail': 'Phone number already exists'}, status=400)
            if enrolment_roll_id and User.objects.filter(enrolment_roll_id=enrolment_roll_id).exclude(id=user_id).exists():
                return JsonResponse({'detail': 'Enrolment roll ID already exists'}, status=400)
            
            # Update user
            user.name = name
            user.email = email if email else None
            user.phone_number = phone if phone else None
            user.whats_app = whats_app if whats_app else None
            if enrolment_roll_id:
                user.enrolment_roll_id = enrolment_roll_id
            
            # Update password only if provided and not blank
            if password:
                user.password = hash_password(password)
            
            # Handle picture (base64 data URL)
            picture_data = (data.get('picture') or '').strip()
            if picture_data and picture_data.startswith('data:'):
                format, imgstr = picture_data.split(';base64,')
                ext = format.split('/')[-1]
                picture_file = ContentFile(base64.b64decode(imgstr), name=f'profile_{uuid.uuid4().hex[:8]}.{ext}')
                user.picture.save(picture_file.name, picture_file, save=False)
            
            user.updated_by = request.web_user.get('user_id')
            user.updated_on = datetime.now()
            user.save()
            
            # Update regional admin
            ra.district_id = district_id if district_id else None
            # VidhanSabhaId/PanchayatId single FKs removed - assignments live in
            # RegionalAdminVidhanSabha / RegionalAdminPanchayat
            ra.village_id = village_id if village_id else None
            ra.age = age if age else None
            ra.gender = gender if gender else None
            ra.date_of_birth = date_of_birth if date_of_birth else None
            ra.contact = contact if contact else None
            ra.full_address = full_address if full_address else None
            ra.education = education if education else None
            ra.guardian_name = guardian_name if guardian_name else None
            ra.guardian_number = guardian_number if guardian_number else None
            ra.updated_by = request.web_user.get('user_id')
            ra.updated_on = datetime.now()
            ra.save()

            # Replace vidhan sabha + panchayat assignments
            self._save_ra_vidhan_sabhas(ra, vidhan_sabha_ids, request.web_user.get('user_id'))
            self._save_ra_panchayats(ra, panchayat_ids, request.web_user.get('user_id'))

            # Log activity
            log_web_activity(request, 'UPDATE', 'RegionalAdmin', record_id=user.id, record_name=user.name)
            
            return JsonResponse({
                'id': user.id,  # Use user.id as the main ID
                'regional_admin_guid_id': ra.regional_admin_guid_id,
                'user_id': user.id,
                'name': user.name,
                'email': user.email,
                'phone_number': user.phone_number,
                'whats_app': user.whats_app,
                'status': user.status,
                'enrolment_roll_id': user.enrolment_roll_id,
                'role_code': user.role.role_code if user.role else None,
                'district_id': ra.district_id,
                'vidhan_sabha_id': vidhan_sabha_ids[0] if vidhan_sabha_ids else None,
                'vidhan_sabha_ids': vidhan_sabha_ids,
                'panchayat_ids': panchayat_ids,
                'village_id': ra.village_id,
                'message': 'Regional Admin updated successfully'
            })
        except Exception as e:
            # Re-raise instead of returning JSON: the caller's transaction.atomic()
            # must roll back. Swallowing here used to COMMIT the half-written row
            # (Users record with no RegionalAdmin profile / assignments).
            raise

    
    @staticmethod
    def _normalize_id_list(value):
        """Normalize a list / comma-string / single id into a list of positive ints."""
        if value is None:
            return []
        if isinstance(value, (list, tuple, set)):
            raw_items = list(value)
        else:
            raw_items = str(value).split(',')
        ids = []
        for item in raw_items:
            try:
                i = int(str(item).strip())
            except (TypeError, ValueError):
                continue
            if i > 0 and i not in ids:
                ids.append(i)
        return ids

    @staticmethod
    def _save_ra_vidhan_sabhas(ra, vidhan_sabha_ids, acting_user_id):
        """Replace a Regional Admin's Vidhan Sabha assignments in RegionalAdminVidhanSabha.
        Old rows are soft-deactivated (status=False) - same convention as the mobile API."""
        now = datetime.now()
        RegionalAdminVidhanSabha.objects.filter(regional_admin=ra).exclude(
            vidhan_sabha_id__in=vidhan_sabha_ids or [0]
        ).filter(status=True).update(status=False, updated_by=acting_user_id, updated_on=now)
        for vs_id in vidhan_sabha_ids:
            vs = VidhanSabha.objects.filter(id=vs_id).first()
            if not vs:
                continue
            row, created = RegionalAdminVidhanSabha.objects.get_or_create(
                regional_admin=ra,
                vidhan_sabha_id=vs.id,
                defaults={
                    'vidhan_sabha_name': vs.name,
                    'status': True,
                    'created_by': acting_user_id,
                    'created_on': now,
                }
            )
            if not created:
                row.status = True
                row.vidhan_sabha_name = vs.name
                row.updated_by = acting_user_id
                row.updated_on = now
                row.save()

    @staticmethod
    def _save_ra_panchayats(ra, panchayat_ids, acting_user_id):
        """Replace a Regional Admin's Panchayat assignments in RegionalAdminPanchayat.
        Old rows are soft-deactivated (status=False) - same convention as the mobile API."""
        now = datetime.now()
        RegionalAdminPanchayat.objects.filter(regional_admin=ra).exclude(
            panchayat_id__in=panchayat_ids or [0]
        ).filter(status=True).update(status=False, updated_by=acting_user_id, updated_on=now)
        for pan_id in panchayat_ids:
            pan = Panchayat.objects.filter(id=pan_id).first()
            if not pan:
                continue
            row, created = RegionalAdminPanchayat.objects.get_or_create(
                regional_admin=ra,
                panchayat_id=pan.id,
                defaults={
                    'panchayat_name': pan.name,
                    'status': True,
                    'created_by': acting_user_id,
                    'created_on': now,
                }
            )
            if not created:
                row.status = True
                row.panchayat_name = pan.name
                row.updated_by = acting_user_id
                row.updated_on = now
                row.save()

    def _delete_regional_admin(self, request):
        try:
            data = json.loads(request.body)
            user_id = data.get('id')  # This is now user_id
            
            if not user_id:
                return JsonResponse({'detail': 'ID is required'}, status=400)
            
            try:
                user = User.objects.get(id=user_id, role__role_code='REGIONAL_ADMIN')
                ra = RegionalAdmin.objects.get(user=user)
            except (User.DoesNotExist, RegionalAdmin.DoesNotExist):
                return JsonResponse({'detail': 'Regional Admin not found'}, status=404)
            
            # Soft delete - set status to False
            ra.status = False
            ra.updated_by = request.web_user.get('user_id')
            ra.updated_on = datetime.now()
            ra.save()
            
            # Also deactivate user
            user.status = False
            user.updated_by = request.web_user.get('user_id')
            user.updated_on = datetime.now()
            user.save()
            
            # Log activity
            log_web_activity(request, 'DELETE', 'RegionalAdmin', record_id=user.id, record_name=user.name)
            
            return JsonResponse({'message': 'Regional Admin deactivated successfully'})
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class DistrictView(PermissionRequiredMixin, View):
    """District management page + API endpoints"""
    template_name = 'esswebapp/pages/constituency/district.html'
    required_module = 'constituency'
    
    def get(self, request):
        # Check if it's an AJAX request for JSON data
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return self._list_districts_api(request)
        
        # Render the HTML page
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def post(self, request):
        # Create new district
        return self._create_district(request)
    
    def put(self, request):
        # Update existing district
        return self._update_district(request)
    
    def delete(self, request):
        # Soft delete (set status=0)
        return self._delete_district(request)
    
    def _get_districts_queryset(self):
        """Get districts ordered by created_on desc"""
        return District.objects.filter(status=True).order_by('-created_on')
    
    def _list_districts_api(self, request):
        """Return paginated districts as JSON for DataTables, or single district if id provided"""
        try:
            
            # If id is provided, return single district
            district_id = request.GET.get('id')
            if district_id:
                try:
                    district = District.objects.filter(status=True).annotate(
                        vidhan_sabha_count=Count('vidhan_sabhas', filter=models.Q(vidhan_sabhas__status=True), distinct=True),
                        panchayat_count=Count('panchayats', filter=models.Q(panchayats__status=True), distinct=True)
                    ).get(id=district_id)
                    return JsonResponse({
                        'id': district.id,
                        'district_guid_id': district.district_guid_id,
                        'name': district.name,
                        'status': district.status,
                        'created_by': district.created_by,
                        'created_on': district.created_on.isoformat() if district.created_on else None,
                        'updated_by': district.updated_by,
                        'updated_on': district.updated_on.isoformat() if district.updated_on else None,
                        'vidhan_sabha_count': district.vidhan_sabha_count,
                        'panchayat_count': district.panchayat_count
                    })
                except District.DoesNotExist:
                    return JsonResponse({'detail': 'District not found'}, status=404)
            
            # Otherwise return paginated list
            districts = self._get_districts_queryset()
            
            # Add related counts (distinct=True prevents the join fan-out:
            # VS count x Panchayat count, e.g. 15 x 651 = 9765)
            districts = districts.annotate(
                vidhan_sabha_count=Count('vidhan_sabhas', filter=models.Q(vidhan_sabhas__status=True), distinct=True),
                panchayat_count=Count('panchayats', filter=models.Q(panchayats__status=True), distinct=True)
            )
            
            # Pagination params
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            
            if search:
                districts = districts.filter(
                    models.Q(name__icontains=search)
                )
            
            total = districts.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            items = []
            for d in districts[start:end]:
                items.append({
                    'id': d.id,
                    'district_guid_id': d.district_guid_id,
                    'name': d.name,
                    'status': d.status,
                    'created_by': d.created_by,
                    'created_on': d.created_on.isoformat() if d.created_on else None,
                    'updated_by': d.updated_by,
                    'updated_on': d.updated_on.isoformat() if d.updated_on else None,
                    'vidhan_sabha_count': d.vidhan_sabha_count,
                    'panchayat_count': d.panchayat_count
                })
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _create_district(self, request):
        try:
            data = json.loads(request.body)
            name = (data.get('name') or '').strip()
            
            if not name:
                return JsonResponse({'detail': 'District name is required'}, status=400)
            
            # Check if district with same name exists
            if District.objects.filter(name__iexact=name, status=True).exists():
                return JsonResponse({'detail': 'A district with this name already exists'}, status=400)
            
            # Get user ID from session
            user_id = request.web_user.get('user_id')
            
            # Generate GUID
            district_guid = str(uuid.uuid4())
            
            district = District.objects.create(
                district_guid_id=district_guid,
                name=name,
                status=True,
                created_by=user_id,
                created_on=datetime.now(),
                updated_by=user_id,
                updated_on=datetime.now()
            )
            
            # Log activity
            log_web_activity(request, 'CREATE', 'District', record_id=district.id, record_name=district.name)
            
            # Return created district with related counts
            return JsonResponse({
                'id': district.id,
                'district_guid_id': district.district_guid_id,
                'name': district.name,
                'status': district.status,
                'created_by': district.created_by,
                'created_on': district.created_on,
                'vidhan_sabha_count': 0,
                'panchayat_count': 0
            }, status=201)
            
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _update_district(self, request):
        try:
            data = json.loads(request.body)
            district_id = data.get('id')
            name = (data.get('name') or '').strip()
            
            if not district_id:
                return JsonResponse({'detail': 'District ID is required'}, status=400)
            
            if not name:
                return JsonResponse({'detail': 'District name is required'}, status=400)
            
            try:
                district = District.objects.get(id=district_id, status=True)
            except District.DoesNotExist:
                return JsonResponse({'detail': 'District not found'}, status=404)
            
            # Check if another district with same name exists
            if District.objects.filter(name__iexact=name, status=True).exclude(id=district_id).exists():
                return JsonResponse({'detail': 'A district with this name already exists'}, status=400)
            
            user_id = request.web_user.get('user_id')
            
            district.name = name
            district.updated_by = user_id
            district.updated_on = datetime.now()
            district.save(update_fields=['name', 'updated_by', 'updated_on'])
            
            # Log activity
            log_web_activity(request, 'UPDATE', 'District', record_id=district.id, record_name=district.name)
            
            # Return updated district with related counts
            return JsonResponse({
                'id': district.id,
                'district_guid_id': district.district_guid_id,
                'name': district.name,
                'status': district.status,
                'updated_by': district.updated_by,
                'updated_on': district.updated_on,
                'vidhan_sabha_count': district.vidhan_sabhas.filter(status=True).count(),
                'panchayat_count': district.panchayats.filter(status=True).count()
            })
            
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _delete_district(self, request):
        try:
            # Get ID from query params or body
            district_id = request.GET.get('id')
            if not district_id:
                try:
                    data = json.loads(request.body)
                    district_id = data.get('id')
                except:
                    pass
            
            if not district_id:
                return JsonResponse({'detail': 'District ID is required'}, status=400)
            
            try:
                district = District.objects.get(id=district_id, status=True)
            except District.DoesNotExist:
                return JsonResponse({'detail': 'District not found'}, status=404)
            
            # Soft delete - set status to False (0)
            district_name = district.name
            district.status = False
            district.updated_by = request.web_user.get('user_id')
            district.updated_on = datetime.now()
            district.save(update_fields=['status', 'updated_by', 'updated_on'])
            
            # Log activity
            log_web_activity(request, 'DELETE', 'District', record_id=district.id, record_name=district_name)
            
            return JsonResponse({'detail': 'District deleted successfully'})
            
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class VidhanSabhaView(PermissionRequiredMixin, View):
    """Vidhan Sabha management page + API endpoints"""
    template_name = 'esswebapp/pages/constituency/vidhan-sabha.html'
    required_module = 'constituency'
    
    def get(self, request):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return self._list_vidhan_sabha_api(request)
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def post(self, request):
        return self._create_vidhan_sabha(request)
    
    def put(self, request):
        return self._update_vidhan_sabha(request)
    
    def delete(self, request):
        return self._delete_vidhan_sabha(request)
    
    def _get_vidhan_sabha_queryset(self):
        return VidhanSabha.objects.filter(status=True).select_related('district').order_by('-created_on')
    
    def _list_vidhan_sabha_api(self, request):
        try:
            
            # If id is provided, return single vidhan sabha
            vs_id = request.GET.get('id')
            if vs_id:
                try:
                    vs = VidhanSabha.objects.filter(status=True).select_related('district').annotate(
                        panchayat_count=Count('panchayats', filter=models.Q(panchayats__status=True), distinct=True)
                    ).get(id=vs_id)
                    
                    return JsonResponse({
                        'id': vs.id,
                        'vidhan_sabha_guid_id': vs.vidhan_sabha_guid_id,
                        'name': vs.name,
                        'status': vs.status,
                        'district_id': vs.district_id,
                        'district_name': vs.district.name if vs.district else None,
                        'created_by': vs.created_by,
                        'created_on': vs.created_on.isoformat() if vs.created_on else None,
                        'updated_by': vs.updated_by,
                        'updated_on': vs.updated_on.isoformat() if vs.updated_on else None,
                        'panchayat_count': vs.panchayat_count
                    })
                except VidhanSabha.DoesNotExist:
                    return JsonResponse({'detail': 'Vidhan Sabha not found'}, status=404)
            
            # Otherwise return paginated list
            queryset = self._get_vidhan_sabha_queryset()
            
            # Filter by district if provided (for cascading dropdowns)
            district_id = request.GET.get('district_id')
            if district_id:
                queryset = queryset.filter(district_id=district_id)
            
            # Add panchayat count (distinct=True guards against join fan-out)
            queryset = queryset.annotate(
                panchayat_count=Count('panchayats', filter=models.Q(panchayats__status=True), distinct=True)
            )
            
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            
            if search:
                queryset = queryset.filter(models.Q(name__icontains=search))
            
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            items = []
            for vs in queryset[start:end]:
                items.append({
                    'id': vs.id,
                    'vidhan_sabha_guid_id': vs.vidhan_sabha_guid_id,
                    'name': vs.name,
                    'status': vs.status,
                    'district_id': vs.district_id,
                    'district_name': vs.district.name if vs.district else None,
                    'created_by': vs.created_by,
                    'created_on': vs.created_on.isoformat() if vs.created_on else None,
                    'updated_by': vs.updated_by,
                    'updated_on': vs.updated_on.isoformat() if vs.updated_on else None,
                    'panchayat_count': vs.panchayat_count
                })
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _create_vidhan_sabha(self, request):
        try:
            data = json.loads(request.body)
            name = (data.get('name') or '').strip()
            district_id = data.get('district_id')
            
            if not name:
                return JsonResponse({'detail': 'Vidhan Sabha name is required'}, status=400)
            if not district_id:
                return JsonResponse({'detail': 'District is required'}, status=400)
            
            if VidhanSabha.objects.filter(name__iexact=name, district_id=district_id, status=True).exists():
                return JsonResponse({'detail': 'A Vidhan Sabha with this name already exists in this district'}, status=400)
            
            user_id = request.web_user.get('user_id')
            vs_guid = str(uuid.uuid4())
            
            vs = VidhanSabha.objects.create(
                vidhan_sabha_guid_id=vs_guid,
                name=name,
                district_id=district_id,
                status=True,
                created_by=user_id,
                created_on=datetime.now(),
                updated_by=user_id,
                updated_on=datetime.now()
            )
            
            # Log activity
            log_web_activity(request, 'CREATE', 'VidhanSabha', record_id=vs.id, record_name=vs.name)
            
            return JsonResponse({
                'id': vs.id,
                'vidhan_sabha_guid_id': vs.vidhan_sabha_guid_id,
                'name': vs.name,
                'status': vs.status,
                'district_id': vs.district_id,
                'district_name': vs.district.name if vs.district else None,
                'created_by': vs.created_by,
                'created_on': vs.created_on,
                'panchayat_count': 0
            }, status=201)
            
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _update_vidhan_sabha(self, request):
        try:
            data = json.loads(request.body)
            vs_id = data.get('id')
            name = (data.get('name') or '').strip()
            district_id = data.get('district_id')
            
            if not vs_id:
                return JsonResponse({'detail': 'Vidhan Sabha ID is required'}, status=400)
            if not name:
                return JsonResponse({'detail': 'Vidhan Sabha name is required'}, status=400)
            if not district_id:
                return JsonResponse({'detail': 'District is required'}, status=400)
            
            try:
                vs = VidhanSabha.objects.get(id=vs_id, status=True)
            except VidhanSabha.DoesNotExist:
                return JsonResponse({'detail': 'Vidhan Sabha not found'}, status=404)
            
            if VidhanSabha.objects.filter(name__iexact=name, district_id=district_id, status=True).exclude(id=vs_id).exists():
                return JsonResponse({'detail': 'A Vidhan Sabha with this name already exists in this district'}, status=400)
            
            user_id = request.web_user.get('user_id')
            vs.name = name
            vs.district_id = district_id
            vs.updated_by = user_id
            vs.updated_on = datetime.now()
            vs.save(update_fields=['name', 'district_id', 'updated_by', 'updated_on'])
            
            # Log activity
            log_web_activity(request, 'UPDATE', 'VidhanSabha', record_id=vs.id, record_name=vs.name)
            
            return JsonResponse({
                'id': vs.id,
                'vidhan_sabha_guid_id': vs.vidhan_sabha_guid_id,
                'name': vs.name,
                'status': vs.status,
                'district_id': vs.district_id,
                'district_name': vs.district.name if vs.district else None,
                'updated_by': vs.updated_by,
                'updated_on': vs.updated_on,
                'panchayat_count': vs.panchayats.filter(status=True).count()
            })
            
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _delete_vidhan_sabha(self, request):
        try:
            vs_id = request.GET.get('id')
            if not vs_id:
                try:
                    data = json.loads(request.body)
                    vs_id = data.get('id')
                except:
                    pass
            
            if not vs_id:
                return JsonResponse({'detail': 'Vidhan Sabha ID is required'}, status=400)
            
            try:
                vs = VidhanSabha.objects.get(id=vs_id, status=True)
            except VidhanSabha.DoesNotExist:
                return JsonResponse({'detail': 'Vidhan Sabha not found'}, status=404)
            
            vs.status = False
            vs_name = vs.name
            vs.updated_by = request.web_user.get('user_id')
            vs.updated_on = datetime.now()
            vs.save(update_fields=['status', 'updated_by', 'updated_on'])
            
            # Log activity
            log_web_activity(request, 'DELETE', 'VidhanSabha', record_id=vs.id, record_name=vs_name)
            
            return JsonResponse({'detail': 'Vidhan Sabha deleted successfully'})
            
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class PanchayatView(PermissionRequiredMixin, View):
    """Panchayat management page + API endpoints"""
    template_name = 'esswebapp/pages/constituency/panchayat.html'
    required_module = 'constituency'
    
    def get(self, request):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return self._list_panchayat_api(request)
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def post(self, request):
        return self._create_panchayat(request)
    
    def put(self, request):
        return self._update_panchayat(request)
    
    def delete(self, request):
        return self._delete_panchayat(request)
    
    def _get_panchayat_queryset(self):
        return Panchayat.objects.filter(status=True).select_related('district', 'vidhan_sabha').order_by('-created_on')
    
    def _list_panchayat_api(self, request):
        try:
            # If id is provided, return single panchayat
            p_id = request.GET.get('id')
            if p_id:
                try:
                    p = Panchayat.objects.filter(status=True).select_related('district', 'vidhan_sabha').annotate(
                        village_count=Count('villages', filter=models.Q(villages__status=True))
                    ).get(id=p_id)
                    
                    return JsonResponse({
                        'id': p.id,
                        'panchayat_guid_id': p.panchayat_guid_id,
                        'name': p.name,
                        'status': p.status,
                        'district_id': p.district_id,
                        'district_name': p.district.name if p.district else None,
                        'vidhan_sabha_id': p.vidhan_sabha_id,
                        'vidhan_sabha_name': p.vidhan_sabha.name if p.vidhan_sabha else None,
                        'created_by': p.created_by,
                        'created_on': p.created_on.isoformat() if p.created_on else None,
                        'updated_by': p.updated_by,
                        'updated_on': p.updated_on.isoformat() if p.updated_on else None,
                        'village_count': p.village_count
                    })
                except Panchayat.DoesNotExist:
                    return JsonResponse({'detail': 'Panchayat not found'}, status=404)
            
            # Otherwise return paginated list
            queryset = self._get_panchayat_queryset()
            
            # Add village count
            queryset = queryset.annotate(
                village_count=Count('villages', filter=models.Q(villages__status=True))
            )
            
            # Filter by district if provided
            district_id = request.GET.get('district_id')
            print("district_id", district_id)
            if district_id:
                queryset = queryset.filter(district_id=district_id)
            
            # Filter by vidhan_sabha if provided (single id or comma-separated list for multi-select)
            vidhan_sabha_id = request.GET.get('vidhan_sabha_id')
            if vidhan_sabha_id:
                vs_ids = [v.strip() for v in vidhan_sabha_id.split(',') if v.strip().isdigit()]
                if vs_ids:
                    queryset = queryset.filter(vidhan_sabha_id__in=vs_ids)
            
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            
            if search:
                queryset = queryset.filter(models.Q(name__icontains=search))
            
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            items = []
            for p in queryset[start:end]:
                items.append({
                    'id': p.id,
                    'panchayat_guid_id': p.panchayat_guid_id,
                    'name': p.name,
                    'status': p.status,
                    'district_id': p.district_id,
                    'district_name': p.district.name if p.district else None,
                    'vidhan_sabha_id': p.vidhan_sabha_id,
                    'vidhan_sabha_name': p.vidhan_sabha.name if p.vidhan_sabha else None,
                    'created_by': p.created_by,
                    'created_on': p.created_on.isoformat() if p.created_on else None,
                    'updated_by': p.updated_by,
                    'updated_on': p.updated_on.isoformat() if p.updated_on else None,
                    'village_count': p.village_count
                })
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _create_panchayat(self, request):
        try:
            data = json.loads(request.body)
            name = (data.get('name') or '').strip()
            district_id = data.get('district_id')
            vidhan_sabha_id = data.get('vidhan_sabha_id')
            
            if not name:
                return JsonResponse({'detail': 'Panchayat name is required'}, status=400)
            if not district_id:
                return JsonResponse({'detail': 'District is required'}, status=400)
            if not vidhan_sabha_id:
                return JsonResponse({'detail': 'Vidhan Sabha is required'}, status=400)
            
            if Panchayat.objects.filter(name__iexact=name, vidhan_sabha_id=vidhan_sabha_id, status=True).exists():
                return JsonResponse({'detail': 'A Panchayat with this name already exists in this Vidhan Sabha'}, status=400)
            
            user_id = request.web_user.get('user_id')
            p_guid = str(uuid.uuid4())
            
            p = Panchayat.objects.create(
                panchayat_guid_id=p_guid,
                name=name,
                district_id=district_id,
                vidhan_sabha_id=vidhan_sabha_id,
                status=True,
                created_by=user_id,
                created_on=datetime.now(),
                updated_by=user_id,
                updated_on=datetime.now()
            )
            
            # Log activity
            log_web_activity(request, 'CREATE', 'Panchayat', record_id=p.id, record_name=p.name)
            
            return JsonResponse({
                'id': p.id,
                'panchayat_guid_id': p.panchayat_guid_id,
                'name': p.name,
                'status': p.status,
                'district_id': p.district_id,
                'district_name': p.district.name if p.district else None,
                'vidhan_sabha_id': p.vidhan_sabha_id,
                'vidhan_sabha_name': p.vidhan_sabha.name if p.vidhan_sabha else None,
                'created_by': p.created_by,
                'created_on': p.created_on,
                'updated_by': p.updated_by,
                'updated_on': p.updated_on,
                'village_count': 0
            }, status=201)
            
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _update_panchayat(self, request):
        try:
            data = json.loads(request.body)
            p_id = data.get('id')
            name = (data.get('name') or '').strip()
            district_id = data.get('district_id')
            vidhan_sabha_id = data.get('vidhan_sabha_id')
            
            if not p_id:
                return JsonResponse({'detail': 'Panchayat ID is required'}, status=400)
            if not name:
                return JsonResponse({'detail': 'Panchayat name is required'}, status=400)
            if not district_id:
                return JsonResponse({'detail': 'District is required'}, status=400)
            if not vidhan_sabha_id:
                return JsonResponse({'detail': 'Vidhan Sabha is required'}, status=400)
            
            try:
                p = Panchayat.objects.get(id=p_id, status=True)
            except Panchayat.DoesNotExist:
                return JsonResponse({'detail': 'Panchayat not found'}, status=404)
            
            if Panchayat.objects.filter(name__iexact=name, vidhan_sabha_id=vidhan_sabha_id, status=True).exclude(id=p_id).exists():
                return JsonResponse({'detail': 'A Panchayat with this name already exists in this Vidhan Sabha'}, status=400)
            
            user_id = request.web_user.get('user_id')
            p.name = name
            p.district_id = district_id
            p.vidhan_sabha_id = vidhan_sabha_id
            p.updated_by = user_id
            p.updated_on = datetime.now()
            p.save(update_fields=['name', 'district_id', 'vidhan_sabha_id', 'updated_by', 'updated_on'])
            
            # Log activity
            log_web_activity(request, 'UPDATE', 'Panchayat', record_id=p.id, record_name=p.name)
            
            return JsonResponse({
                'id': p.id,
                'panchayat_guid_id': p.panchayat_guid_id,
                'name': p.name,
                'status': p.status,
                'district_id': p.district_id,
                'district_name': p.district.name if p.district else None,
                'vidhan_sabha_id': p.vidhan_sabha_id,
                'vidhan_sabha_name': p.vidhan_sabha.name if p.vidhan_sabha else None,
                'created_by': p.created_by,
                'created_on': p.created_on,
                'updated_by': p.updated_by,
                'updated_on': p.updated_on,
                'village_count': p.villages.filter(status=True).count()
            })
            
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _delete_panchayat(self, request):
        try:
            p_id = request.GET.get('id')
            if not p_id:
                try:
                    data = json.loads(request.body)
                    p_id = data.get('id')
                except:
                    pass
            
            if not p_id:
                return JsonResponse({'detail': 'Panchayat ID is required'}, status=400)
            
            try:
                p = Panchayat.objects.get(id=p_id, status=True)
            except Panchayat.DoesNotExist:
                return JsonResponse({'detail': 'Panchayat not found'}, status=404)
            
            p.status = False
            p_name = p.name
            p.updated_by = request.web_user.get('user_id')
            p.updated_on = datetime.now()
            p.save(update_fields=['status', 'updated_by', 'updated_on'])
            
            # Log activity
            log_web_activity(request, 'DELETE', 'Panchayat', record_id=p.id, record_name=p_name)
            
            return JsonResponse({'detail': 'Panchayat deleted successfully'})
            
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class VillageView(PermissionRequiredMixin, View):
    """Village management page + API endpoints"""
    template_name = 'esswebapp/pages/constituency/village.html'
    required_module = 'constituency'
    
    def get(self, request):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return self._list_village_api(request)
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def post(self, request):
        return self._create_village(request)
    
    def put(self, request):
        return self._update_village(request)
    
    def delete(self, request):
        return self._delete_village(request)
    
    def _get_village_queryset(self):
        return Village.objects.filter(status=True).select_related('district', 'vidhan_sabha', 'panchayat').order_by('-created_on')
    
    def _list_village_api(self, request):
        try:
            v_id = request.GET.get('id')
            if v_id:
                try:
                    v = Village.objects.filter(status=True).select_related('district', 'vidhan_sabha', 'panchayat').get(id=v_id)
                    
                    return JsonResponse({
                        'id': v.id,
                        'village_guid_id': v.village_guid_id,
                        'name': v.name,
                        'status': v.status,
                        'district_id': v.district_id,
                        'district_name': v.district.name if v.district else None,
                        'vidhan_sabha_id': v.vidhan_sabha_id,
                        'vidhan_sabha_name': v.vidhan_sabha.name if v.vidhan_sabha else None,
                        'panchayat_id': v.panchayat_id,
                        'panchayat_name': v.panchayat.name if v.panchayat else None,
                        'created_by': v.created_by,
                        'created_on': v.created_on.isoformat() if v.created_on else None,
                        'updated_by': v.updated_by,
                        'updated_on': v.updated_on.isoformat() if v.updated_on else None
                    })
                except Village.DoesNotExist:
                    return JsonResponse({'detail': 'Village not found'}, status=404)
            
            queryset = self._get_village_queryset()
            
            # Filter by district if provided
            district_id = request.GET.get('district_id')
            if district_id:
                queryset = queryset.filter(district_id=district_id)
            
            # Filter by vidhan_sabha if provided
            vidhan_sabha_id = request.GET.get('vidhan_sabha_id')
            if vidhan_sabha_id:
                queryset = queryset.filter(vidhan_sabha_id=vidhan_sabha_id)
            
            # Filter by panchayat if provided
            panchayat_id = request.GET.get('panchayat_id')
            if panchayat_id:
                queryset = queryset.filter(panchayat_id=panchayat_id)
            
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            
            if search:
                queryset = queryset.filter(models.Q(name__icontains=search))
            
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            items = []
            for v in queryset[start:end]:
                items.append({
                    'id': v.id,
                    'village_guid_id': v.village_guid_id,
                    'name': v.name,
                    'status': v.status,
                    'district_id': v.district_id,
                    'district_name': v.district.name if v.district else None,
                    'vidhan_sabha_id': v.vidhan_sabha_id,
                    'vidhan_sabha_name': v.vidhan_sabha.name if v.vidhan_sabha else None,
                    'panchayat_id': v.panchayat_id,
                    'panchayat_name': v.panchayat.name if v.panchayat else None,
                    'created_by': v.created_by,
                    'created_on': v.created_on.isoformat() if v.created_on else None,
                    'updated_by': v.updated_by,
                    'updated_on': v.updated_on.isoformat() if v.updated_on else None
                })
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _create_village(self, request):
        try:
            data = json.loads(request.body)
            name = (data.get('name') or '').strip()
            district_id = data.get('district_id')
            vidhan_sabha_id = data.get('vidhan_sabha_id')
            panchayat_id = data.get('panchayat_id')
            
            if not name:
                return JsonResponse({'detail': 'Village name is required'}, status=400)
            if not district_id:
                return JsonResponse({'detail': 'District is required'}, status=400)
            if not vidhan_sabha_id:
                return JsonResponse({'detail': 'Vidhan Sabha is required'}, status=400)
            if not panchayat_id:
                return JsonResponse({'detail': 'Panchayat is required'}, status=400)
            
            if Village.objects.filter(name__iexact=name, panchayat_id=panchayat_id, status=True).exists():
                return JsonResponse({'detail': 'A Village with this name already exists in this Panchayat'}, status=400)
            
            user_id = request.web_user.get('user_id')
            v_guid = str(uuid.uuid4())
            
            v = Village.objects.create(
                village_guid_id=v_guid,
                name=name,
                district_id=district_id,
                vidhan_sabha_id=vidhan_sabha_id,
                panchayat_id=panchayat_id,
                status=True,
                created_by=user_id,
                created_on=datetime.now(),
            )
            
            # Log activity
            log_web_activity(request, 'CREATE', 'Village', record_id=v.id, record_name=v.name)
            
            return JsonResponse({
                'id': v.id,
                'village_guid_id': v.village_guid_id,
                'name': v.name,
                'status': v.status,
                'district_id': v.district_id,
                'district_name': v.district.name if v.district else None,
                'vidhan_sabha_id': v.vidhan_sabha_id,
                'vidhan_sabha_name': v.vidhan_sabha.name if v.vidhan_sabha else None,
                'panchayat_id': v.panchayat_id,
                'panchayat_name': v.panchayat.name if v.panchayat else None,
                'created_by': v.created_by,
                'created_on': v.created_on,
                'updated_by': v.updated_by,
                'updated_on': v.updated_on
            }, status=201)
            
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _update_village(self, request):
        try:
            data = json.loads(request.body)
            v_id = data.get('id')
            name = (data.get('name') or '').strip()
            district_id = data.get('district_id')
            vidhan_sabha_id = data.get('vidhan_sabha_id')
            panchayat_id = data.get('panchayat_id')
            
            if not v_id:
                return JsonResponse({'detail': 'Village ID is required'}, status=400)
            if not name:
                return JsonResponse({'detail': 'Village name is required'}, status=400)
            if not district_id:
                return JsonResponse({'detail': 'District is required'}, status=400)
            if not vidhan_sabha_id:
                return JsonResponse({'detail': 'Vidhan Sabha is required'}, status=400)
            if not panchayat_id:
                return JsonResponse({'detail': 'Panchayat is required'}, status=400)
            
            try:
                v = Village.objects.get(id=v_id, status=True)
            except Village.DoesNotExist:
                return JsonResponse({'detail': 'Village not found'}, status=404)
            
            if Village.objects.filter(name__iexact=name, panchayat_id=panchayat_id, status=True).exclude(id=v_id).exists():
                return JsonResponse({'detail': 'A Village with this name already exists in this Panchayat'}, status=400)
            
            user_id = request.web_user.get('user_id')
            v.name = name
            v.district_id = district_id
            v.vidhan_sabha_id = vidhan_sabha_id
            v.panchayat_id = panchayat_id
            v.updated_by = user_id
            v.updated_on = datetime.now()
            v.save(update_fields=['name', 'district_id', 'vidhan_sabha_id', 'panchayat_id', 'updated_by', 'updated_on'])
            
            # Log activity
            log_web_activity(request, 'UPDATE', 'Village', record_id=v.id, record_name=v.name)
            
            return JsonResponse({
                'id': v.id,
                'village_guid_id': v.village_guid_id,
                'name': v.name,
                'status': v.status,
                'district_id': v.district_id,
                'district_name': v.district.name if v.district else None,
                'vidhan_sabha_id': v.vidhan_sabha_id,
                'vidhan_sabha_name': v.vidhan_sabha.name if v.vidhan_sabha else None,
                'panchayat_id': v.panchayat_id,
                'panchayat_name': v.panchayat.name if v.panchayat else None,
                'created_by': v.created_by,
                'created_on': v.created_on,
                'updated_by': v.updated_by,
                'updated_on': v.updated_on
            })
            
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _delete_village(self, request):
        try:
            v_id = request.GET.get('id')
            if not v_id:
                try:
                    data = json.loads(request.body)
                    v_id = data.get('id')
                except:
                    pass
            
            if not v_id:
                return JsonResponse({'detail': 'Village ID is required'}, status=400)
            
            try:
                v = Village.objects.get(id=v_id, status=True)
            except Village.DoesNotExist:
                return JsonResponse({'detail': 'Village not found'}, status=404)
            
            v.status = False
            v_name = v.name
            v.updated_by = request.web_user.get('user_id')
            v.updated_on = datetime.now()
            v.save(update_fields=['status', 'updated_by', 'updated_on'])
            
            # Log activity
            log_web_activity(request, 'DELETE', 'Village', record_id=v.id, record_name=v_name)
            
            return JsonResponse({'detail': 'Village deleted successfully'})
            
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
                
       
class TeacherView(PermissionRequiredMixin, View):
    """Teacher management page + API endpoints"""
    template_name = 'esswebapp/pages/users/teacher.html'
    required_module = 'teachers'
    
    def get(self, request):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return self._list_teachers_api(request)
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def post(self, request):
        return self._create_teacher(request)
    
    def put(self, request):
        return self._update_teacher(request)
    
    def delete(self, request):
        return self._delete_teacher(request)
    
    def _get_teachers_queryset(self):
        """Get teachers ordered by created_on desc"""
        return get_user_accessible_teachers_user_queryset(self.request).select_related('role', 'teacher').order_by('-created_on')
    
    def _list_teachers_api(self, request):
        try:
            teacher_id = request.GET.get('id')
            if teacher_id:
                try:
                    user = self._get_teachers_queryset().get(id=teacher_id)
                    
                    # Get Teacher profile
                    try:
                        teacher = Teacher.objects.select_related(
                            'district', 'vidhan_sabha', 'panchayat', 'village'
                        ).get(user=user, status=True)
                        teacher_guid = teacher.teacher_guid_id
                        teacher_district = teacher.district_id
                        teacher_district_name = teacher.district.name if teacher.district else None
                        teacher_vidhan_sabha = teacher.vidhan_sabha_id
                        teacher_vidhan_sabha_name = teacher.vidhan_sabha.name if teacher.vidhan_sabha else None
                        teacher_panchayat = teacher.panchayat_id
                        teacher_panchayat_name = teacher.panchayat.name if teacher.panchayat else None
                        teacher_village = teacher.village_id
                        teacher_village_name = teacher.village.name if teacher.village else None
                        teacher_age = teacher.age
                        teacher_gender = teacher.gender
                        teacher_dob = teacher.date_of_birth
                        teacher_contact = teacher.contact
                        teacher_full_address = teacher.full_address
                        teacher_education = teacher.education
                        teacher_guardian_name = teacher.guardian_name
                        teacher_guardian_number = teacher.guardian_number
                        teacher_enrollment = teacher.enrollment_date
                        teacher_created_by = teacher.created_by
                        teacher_created_on = teacher.created_on
                        teacher_updated_by = teacher.updated_by
                        teacher_updated_on = teacher.updated_on
                    except Teacher.DoesNotExist:
                        teacher_guid = None
                        teacher_district = None
                        teacher_district_name = None
                        teacher_vidhan_sabha = None
                        teacher_vidhan_sabha_name = None
                        teacher_panchayat = None
                        teacher_panchayat_name = None
                        teacher_village = None
                        teacher_village_name = None
                        teacher_age = None
                        teacher_gender = None
                        teacher_dob = None
                        teacher_contact = None
                        teacher_full_address = None
                        teacher_education = None
                        teacher_guardian_name = None
                        teacher_guardian_number = None
                        teacher_enrollment = None
                        teacher_created_by = user.created_by
                        teacher_created_on = user.created_on
                        teacher_updated_by = user.updated_by
                        teacher_updated_on = user.updated_on
                    
                    return JsonResponse({
                        'id': user.id,
                        'teacher_guid_id': teacher_guid,
                        'user_id': user.id,
                        'name': user.name,
                        'email': user.email,
                        'phone_number': user.phone_number,
                        'whats_app': user.whats_app,
                        'picture': user.picture.url if user.picture else None,
                        'status': user.status,
                        'enrolment_roll_id': user.enrolment_roll_id,
                        'role_id': user.role_id,
                        'role_code': user.role.role_code if user.role else None,
                        'district_id': teacher_district,
                        'district_name': teacher_district_name,
                        'vidhan_sabha_id': teacher_vidhan_sabha,
                        'vidhan_sabha_name': teacher_vidhan_sabha_name,
                        'panchayat_id': teacher_panchayat,
                        'panchayat_name': teacher_panchayat_name,
                        'village_id': teacher_village,
                        'village_name': teacher_village_name,
                        'age': teacher_age,
                        'gender': teacher_gender,
                        'date_of_birth': teacher_dob,
                        'contact': teacher_contact,
                        'full_address': teacher_full_address,
                        'education': teacher_education,
                        'guardian_name': teacher_guardian_name,
                        'guardian_number': teacher_guardian_number,
                        'enrollment_date': teacher_enrollment,
                        'created_by': teacher_created_by,
                        'created_on': teacher_created_on.isoformat() if teacher_created_on else None,
                        'updated_by': teacher_updated_by,
                        'updated_on': teacher_updated_on.isoformat() if teacher_updated_on else None
                    })
                except User.DoesNotExist:
                    return JsonResponse({'detail': 'Teacher not found'}, status=404)
            
            queryset = self._get_teachers_queryset()
            
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            
            if search:
                queryset = queryset.filter(
                    models.Q(name__icontains=search) |
                    models.Q(email__icontains=search) |
                    models.Q(phone_number__icontains=search) |
                    models.Q(enrolment_roll_id__icontains=search)
                )
            
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            items = []
            for user in queryset[start:end]:
                # Get teacher profile
                try:
                    teacher = Teacher.objects.select_related(
                        'district', 'vidhan_sabha', 'panchayat', 'village'
                    ).get(user=user, status=True)
                    district_name = teacher.district.name if teacher.district else None
                    vidhan_sabha_name = teacher.vidhan_sabha.name if teacher.vidhan_sabha else None
                    panchayat_name = teacher.panchayat.name if teacher.panchayat else None
                    village_name = teacher.village.name if teacher.village else None
                except Teacher.DoesNotExist:
                    district_name = None
                    vidhan_sabha_name = None
                    panchayat_name = None
                    village_name = None
                
                items.append({
                    'id': user.id,
                    'teacher_guid_id': teacher.teacher_guid_id if hasattr(user, 'teacher') else None,
                    'user_id': user.id,
                    'name': user.name,
                    'email': user.email,
                    'phone_number': user.phone_number,
                    'whats_app': user.whats_app,
                    'picture': user.picture.url if user.picture else None,
                    'status': user.status,
                    'enrolment_roll_id': user.enrolment_roll_id,
                    'role_code': user.role.role_code if user.role else None,
                    'district_id': teacher.district_id if hasattr(user, 'teacher') else None,
                    'district_name': district_name,
                    'vidhan_sabha_id': teacher.vidhan_sabha_id if hasattr(user, 'teacher') else None,
                    'vidhan_sabha_name': vidhan_sabha_name,
                    'panchayat_id': teacher.panchayat_id if hasattr(user, 'teacher') else None,
                    'panchayat_name': panchayat_name,
                    'village_id': teacher.village_id if hasattr(user, 'teacher') else None,
                    'village_name': village_name,
                    'age': teacher.age if hasattr(user, 'teacher') else None,
                    'gender': teacher.gender if hasattr(user, 'teacher') else None,
                    'date_of_birth': teacher.date_of_birth if hasattr(user, 'teacher') else None,
                    'contact': teacher.contact if hasattr(user, 'teacher') else None,
                    'full_address': teacher.full_address if hasattr(user, 'teacher') else None,
                    'education': teacher.education if hasattr(user, 'teacher') else None,
                    'guardian_name': teacher.guardian_name if hasattr(user, 'teacher') else None,
                    'guardian_number': teacher.guardian_number if hasattr(user, 'teacher') else None,
                    'enrollment_date': teacher.enrollment_date.isoformat() if hasattr(user, 'teacher') and teacher.enrollment_date else None,
                    'created_on': user.created_on.isoformat() if user.created_on else None,
                    'updated_on': user.updated_on.isoformat() if user.updated_on else None
                })
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    @transaction.atomic
    def _create_teacher(self, request):
        try:
            data = json.loads(request.body)
            print("data", data)
            
            name = (data.get('name') or '').strip()
            email = (data.get('email') or '').strip().lower()
            phone = (data.get('phone_number') or '').strip()
            whats_app = (data.get('whats_app') or '').strip()
            password = (data.get('password') or '').strip()
            enrolment_roll_id = (data.get('enrolment_roll_id') or '').strip()
            district_id = data.get('district_id')
            vidhan_sabha_id = data.get('vidhan_sabha_id')
            panchayat_id = data.get('panchayat_id')
            village_id = data.get('village_id')
            age = data.get('age')
            gender = (data.get('gender') or '').strip()
            date_of_birth = (data.get('date_of_birth') or '').strip()
            full_address = (data.get('full_address') or '').strip()
            education = (data.get('education') or '').strip()
            guardian_name = (data.get('guardian_name') or '').strip()
            guardian_number = (data.get('guardian_number') or '').strip()
            enrollment_date_raw = data.get('enrollment_date')
            enrollment_date = enrollment_date_raw if enrollment_date_raw else None
            contact = (data.get('contact') or '').strip()
            
            if not name:
                return JsonResponse({'detail': 'Name is required'}, status=400)
            if not password:
                return JsonResponse({'detail': 'Password is required'}, status=400)
            if not phone:
                return JsonResponse({'detail': 'Phone number is required'}, status=400)
            if not district_id:
                return JsonResponse({'detail': 'District is required'}, status=400)
            if not vidhan_sabha_id:
                return JsonResponse({'detail': 'Vidhan Sabha is required'}, status=400)
            if not panchayat_id:
                return JsonResponse({'detail': 'Panchayat is required'}, status=400)
            if not village_id:
                return JsonResponse({'detail': 'Village is required'}, status=400)
            
            if email and User.objects.filter(email=email).exists():
                return JsonResponse({'detail': 'Email already exists'}, status=400)
            if User.objects.filter(phone_number=phone).exists():
                return JsonResponse({'detail': 'Phone number already exists'}, status=400)
            if enrolment_roll_id and User.objects.filter(enrolment_roll_id=enrolment_roll_id).exists():
                return JsonResponse({'detail': 'Enrolment roll ID already exists'}, status=400)
            
            # Get TEACHER role
            teacher_role = Role.objects.filter(role_code='TEACHER', status=True).first()
            if not teacher_role:
                return JsonResponse({'detail': 'TEACHER role not configured'}, status=500)
            
            # Handle picture (base64 data URL)
            picture_data = (data.get('picture') or '').strip()
            picture_file = None
            if picture_data and picture_data.startswith('data:'):
                format, imgstr = picture_data.split(';base64,')
                ext = format.split('/')[-1]
                picture_file = ContentFile(base64.b64decode(imgstr), name=f'profile_{uuid.uuid4().hex[:8]}.{ext}')
            
            # Create user
            user = User.objects.create(
                name=name,
                email=email if email else None,
                phone_number=phone if phone else None,
                whats_app=whats_app if whats_app else None,
                password=hash_password(password),
                enrolment_roll_id=enrolment_roll_id if enrolment_roll_id else None,
                role=teacher_role,
                status=True,
                created_by=request.web_user.get('user_id'),
                created_on=datetime.now()
            )
            print("user created", user)
            
            # Save picture if provided
            if picture_file:
                user.picture.save(picture_file.name, picture_file, save=True)
            
            # Create Teacher profile
            teacher = Teacher.objects.create(
                teacher_guid_id=str(uuid.uuid4()),
                user=user,
                district_id=district_id if district_id else None,
                vidhan_sabha_id=vidhan_sabha_id if vidhan_sabha_id else None,
                panchayat_id=panchayat_id if panchayat_id else None,
                village_id=village_id if village_id else None,
                age=age if age else None,
                gender=gender if gender else None,
                date_of_birth=date_of_birth if date_of_birth else None,
                contact=contact if contact else None,
                full_address=full_address if full_address else None,
                education=education if education else None,
                guardian_name=guardian_name if guardian_name else None,
                guardian_number=guardian_number if guardian_number else None,
                status=True,
                enrollment_date=enrollment_date,
                created_by=request.web_user.get('user_id'),
                created_on=datetime.now()
            )
            print("teacher created", teacher)

            # Log activity
            log_web_activity(request, 'CREATE', 'Teacher', record_id=user.id, record_name=user.name)

            # Parse enrollment_date if provided
            if enrollment_date:
                try:
                    teacher.enrollment_date = datetime.strptime(enrollment_date, '%Y-%m-%d').date()
                    teacher.save(update_fields=['enrollment_date'])
                except ValueError:
                    try:
                        teacher.enrollment_date = datetime.fromisoformat(enrollment_date.replace('Z', '+00:00')).date()
                        teacher.save(update_fields=['enrollment_date'])
                    except ValueError:
                        pass
            
            return JsonResponse({
                'id': user.id,
                'teacher_guid_id': teacher.teacher_guid_id,
                'user_id': user.id,
                'name': user.name,
                'email': user.email,
                'phone_number': user.phone_number,
                'whats_app': user.whats_app,
                'picture': user.picture.url if user.picture else None,
                'status': user.status,
                'enrolment_roll_id': user.enrolment_roll_id,
                'role_code': user.role.role_code,
                'district_id': teacher.district_id,
                'vidhan_sabha_id': teacher.vidhan_sabha_id,
                'panchayat_id': teacher.panchayat_id,
                'village_id': teacher.village_id,
                'message': 'Teacher created successfully'
            }, status=201)
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    @transaction.atomic
    def _update_teacher(self, request):
        try:
            data = json.loads(request.body)
            user_id = data.get('id')
            print("user_id", user_id)
            
            if not user_id:
                return JsonResponse({'detail': 'ID is required'}, status=400)
            
            try:
                user = User.objects.get(id=user_id, role__role_code='TEACHER', status=True)
                teacher = Teacher.objects.get(user=user, status=True)
            except (User.DoesNotExist, Teacher.DoesNotExist):
                return JsonResponse({'detail': 'Teacher not found'}, status=404)
            
            name = (data.get('name') or '').strip()
            email = (data.get('email') or '').strip().lower()
            phone = (data.get('phone_number') or '').strip()
            whats_app = (data.get('whats_app') or '').strip()
            enrolment_roll_id = (data.get('enrolment_roll_id') or '').strip()
            district_id = data.get('district_id')
            vidhan_sabha_id = data.get('vidhan_sabha_id')
            panchayat_id = data.get('panchayat_id')
            village_id = data.get('village_id')
            age = data.get('age')
            gender = (data.get('gender') or '').strip()
            date_of_birth = (data.get('date_of_birth') or '').strip()
            contact = (data.get('contact') or '').strip()
            full_address = (data.get('full_address') or '').strip()
            education = (data.get('education') or '').strip()
            guardian_name = (data.get('guardian_name') or '').strip()
            guardian_number = (data.get('guardian_number') or '').strip()
            enrollment_date_raw = data.get('enrollment_date')
            enrollment_date = enrollment_date_raw if enrollment_date_raw else None
            password = (data.get('password') or '').strip()
            
            if name:
                user.name = name
            if email and email != user.email:
                if User.objects.filter(email=email).exclude(id=user_id).exists():
                    return JsonResponse({'detail': 'Email already exists'}, status=400)
                user.email = email
            if phone and phone != user.phone_number:
                if User.objects.filter(phone_number=phone).exclude(id=user_id).exists():
                    return JsonResponse({'detail': 'Phone number already exists'}, status=400)
                user.phone_number = phone
            if whats_app is not None:
                user.whats_app = whats_app if whats_app else None
            if enrolment_roll_id is not None:
                if enrolment_roll_id and User.objects.filter(enrolment_roll_id=enrolment_roll_id).exclude(id=user_id).exists():
                    return JsonResponse({'detail': 'Enrolment roll ID already exists'}, status=400)
                user.enrolment_roll_id = enrolment_roll_id if enrolment_roll_id else None
            
            # Update password if provided
            if password:
                user.password = hash_password(password)
            
            user.updated_by = request.web_user.get('user_id')
            user.updated_on = datetime.now()
            user.save()
            
            # Handle picture (base64 data URL)
            picture_data = (data.get('picture') or '').strip()
            if picture_data and picture_data.startswith('data:'):
                format, imgstr = picture_data.split(';base64,')
                ext = format.split('/')[-1]
                picture_file = ContentFile(base64.b64decode(imgstr), name=f'profile_{uuid.uuid4().hex[:8]}.{ext}')
                user.picture.save(picture_file.name, picture_file, save=True)
            
            # Update teacher profile
            if district_id is not None:
                teacher.district_id = district_id if district_id else None
            if vidhan_sabha_id is not None:
                teacher.vidhan_sabha_id = vidhan_sabha_id if vidhan_sabha_id else None
            if panchayat_id is not None:
                teacher.panchayat_id = panchayat_id if panchayat_id else None
            if village_id is not None:
                teacher.village_id = village_id if village_id else None
            if age is not None:
                teacher.age = age if age else None
            if gender is not None:
                teacher.gender = gender if gender else None
            if date_of_birth is not None:
                teacher.date_of_birth = date_of_birth if date_of_birth else None
            if contact is not None:
                teacher.contact = contact if contact else None
            if full_address is not None:
                teacher.full_address = full_address if full_address else None
            if education is not None:
                teacher.education = education if education else None
            if guardian_name is not None:
                teacher.guardian_name = guardian_name if guardian_name else None
            if guardian_number is not None:
                teacher.guardian_number = guardian_number if guardian_number else None
            if enrollment_date is not None:
                if enrollment_date:
                    try:
                        teacher.enrollment_date = datetime.strptime(enrollment_date, '%Y-%m-%d').date()
                    except ValueError:
                        try:
                            teacher.enrollment_date = datetime.fromisoformat(enrollment_date.replace('Z', '+00:00')).date()
                        except ValueError:
                            pass
                else:
                    teacher.enrollment_date = None
            
            teacher.updated_by = request.web_user.get('user_id')
            teacher.updated_on = datetime.now()
            teacher.save()
            
            # Log activity
            log_web_activity(request, 'UPDATE', 'Teacher', record_id=user.id, record_name=user.name)
            
            return JsonResponse({
                'id': user.id,
                'teacher_guid_id': teacher.teacher_guid_id,
                'user_id': user.id,
                'name': user.name,
                'email': user.email,
                'phone_number': user.phone_number,
                'whats_app': user.whats_app,
                'picture': user.picture.url if user.picture else None,
                'status': user.status,
                'enrolment_roll_id': user.enrolment_roll_id,
                'role_code': user.role.role_code,
                'district_id': teacher.district_id,
                'vidhan_sabha_id': teacher.vidhan_sabha_id,
                'panchayat_id': teacher.panchayat_id,
                'village_id': teacher.village_id,
                'message': 'Teacher updated successfully'
            })
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _delete_teacher(self, request):
        try:
            teacher_id = request.GET.get('id')
            if not teacher_id:
                try:
                    data = json.loads(request.body)
                    teacher_id = data.get('id')
                except:
                    pass
            
            if not teacher_id:
                return JsonResponse({'detail': 'Teacher ID is required'}, status=400)
            
            try:
                user = User.objects.get(id=teacher_id, role__role_code='TEACHER', status=True)
                teacher = Teacher.objects.get(user=user, status=True)
            except (User.DoesNotExist, Teacher.DoesNotExist):
                return JsonResponse({'detail': 'Teacher not found'}, status=404)
            
            user.status = False
            teacher_name = user.name
            user.updated_by = request.web_user.get('user_id')
            user.updated_on = datetime.now()
            user.save(update_fields=['status', 'updated_by', 'updated_on'])
            
            teacher.status = False
            teacher.updated_by = request.web_user.get('user_id')
            teacher.updated_on = datetime.now()
            teacher.save(update_fields=['status', 'updated_by', 'updated_on'])
            
            # Log activity
            log_web_activity(request, 'DELETE', 'Teacher', record_id=user.id, record_name=teacher_name)
            
            return JsonResponse({'detail': 'Teacher deactivated successfully'})
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


class CenterView(PermissionRequiredMixin, View):
    """Educational Center management page + API endpoints"""
    template_name = 'esswebapp/pages/centres/educational-centre.html'
    required_module = 'centres'
    
    def get(self, request):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return self._list_centers_api(request)
        return render(request, self.template_name, {
            'user': get_user_json(request.web_user),
            'GOOGLE_MAPS_API_KEY': GOOGLE_MAPS_API_KEY
        })
    
    def post(self, request):
        return self._create_center(request)
    
    def put(self, request):
        return self._update_center(request)
    
    def patch(self, request):
        action = request.GET.get('action')
        if action == 'activate':
            return self._activate_center(request)
        return JsonResponse({'detail': 'Invalid action'}, status=400)
    
    def delete(self, request):
        return self._delete_center(request)
    
    def _get_centers_queryset(self):
        """Get ALL centers (including inactive) ordered by created_on desc"""
        return get_user_accessible_centers_queryset(self.request, include_inactive=True).select_related('district', 'vidhan_sabha', 'panchayat', 'village').order_by('-created_on')
    
    def _get_user_names_map(self, user_ids):
        """Batch-fetch user names for the given ids (RA / teacher display)."""
        ids = [i for i in set(user_ids) if i]
        if not ids:
            return {}
        return dict(User.objects.filter(id__in=ids).values_list('id', 'name'))
    
    def _get_student_counts_map(self, center_ids):
        """Batch-count active students per center."""
        if not center_ids:
            return {}
        return dict(
            Student.objects.filter(center_id__in=center_ids, status=True)
            .values('center_id').annotate(cnt=Count('id'))
            .values_list('center_id', 'cnt')
        )
    
    def _list_centers_api(self, request):
        try:
            center_id = request.GET.get('id')
            if center_id:
                try:
                    center = self._get_centers_queryset().get(id=center_id)
                    name_map = self._get_user_names_map([
                        center.assigned_regional_admin, center.assigned_teachers
                    ])
                    student_counts = self._get_student_counts_map([center.id])
                    return JsonResponse(self._serialize_center(center, name_map, student_counts))
                except Center.DoesNotExist:
                    return JsonResponse({'detail': 'Center not found'}, status=404)
            
            queryset = self._get_centers_queryset()
            
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            # Location verification filter: empty / unknown value = show all centres.
            location_status = request.GET.get('location_status', '').strip().upper()
            # Regional Admin filter: empty = show all centres.
            regional_admin = request.GET.get('regional_admin', '').strip()
            # Status filter: empty = show all centres, 'Active' or 'Inactive'
            status_filter = request.GET.get('status', '').strip()
            
            if location_status in ('VERIFIED', 'PENDING'):
                queryset = queryset.filter(location_status=location_status)
            
            if regional_admin:
                queryset = queryset.filter(assigned_regional_admin=regional_admin)
            
            if status_filter == 'Active':
                queryset = queryset.filter(status=True)
            elif status_filter == 'Inactive':
                queryset = queryset.filter(status=False)
            
            if search:
                queryset = queryset.filter(
                    models.Q(center_name__icontains=search) |
                    models.Q(address__icontains=search) |
                    models.Q(district__name__icontains=search) |
                    models.Q(village__name__icontains=search)
                )
            
            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size
            
            start = (page - 1) * page_size
            end = start + page_size
            
            centers_page = list(queryset[start:end])
            
            # Batch-fetch related display data (avoids N+1 queries)
            user_ids = []
            for c in centers_page:
                if c.assigned_regional_admin:
                    user_ids.append(c.assigned_regional_admin)
                if c.assigned_teachers:
                    user_ids.append(c.assigned_teachers)
                if c.location_verified_by_id:
                    user_ids.append(c.location_verified_by_id)
            name_map = self._get_user_names_map(user_ids)
            student_counts = self._get_student_counts_map([c.id for c in centers_page])

            if request.GET.get('export') == '1':
                items = [
                    {
                        'center_name': center.center_name,
                        'village_name': center.village.name if center.village else '',
                        'assigned_regional_admin_name': name_map.get(
                            center.assigned_regional_admin, 'Unassigned'
                        ),
                        'assigned_teacher_name': name_map.get(
                            center.assigned_teachers, 'Unassigned'
                        ),
                        'student_count': student_counts.get(center.id, 0),
                        'started_date': (
                            center.started_date.isoformat()
                            if center.started_date else None
                        ),
                        'status': 'Active' if center.status else 'Inactive',
                        'location_status': center.location_status,
                        'location_verified_at': (
                            center.location_verified_at.isoformat()
                            if center.location_verified_at else None
                        ),
                        'location_verified_by_name': name_map.get(
                            center.location_verified_by_id, ''
                        ),
                    }
                    for center in centers_page
                ]
                return JsonResponse({
                    'results': items,
                    'count': total,
                    'page': page,
                    'page_size': page_size,
                    'total_pages': total_pages,
                })

            items = [
                self._serialize_center(c, name_map, student_counts)
                for c in centers_page
            ]
            
            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _serialize_center(self, center, name_map=None, student_counts=None):
        name_map = name_map or {}
        student_counts = student_counts or {}
        
        # Build teacher object with full details
        teacher_obj = None
        if center.assigned_teachers:
            try:
                teacher_user = User.objects.select_related('role', 'teacher').get(
                    id=center.assigned_teachers, status=True, role__role_code='TEACHER'
                )
                try:
                    teacher_profile = Teacher.objects.select_related(
                        'district', 'vidhan_sabha', 'panchayat', 'village'
                    ).get(user=teacher_user, status=True)
                    teacher_obj = {
                        'id': teacher_user.id,
                        'teacher_guid_id': teacher_profile.teacher_guid_id,
                        'name': teacher_user.name,
                        'email': teacher_user.email,
                        'phone': teacher_user.phone_number,
                        'whatsapp': teacher_user.whats_app,
                        'image': teacher_user.picture.url if teacher_user.picture else None,
                        'dob': teacher_profile.date_of_birth.isoformat() if teacher_profile.date_of_birth and hasattr(teacher_profile.date_of_birth, 'isoformat') else (teacher_profile.date_of_birth if teacher_profile.date_of_birth else None),
                        'age': teacher_profile.age,
                        'gender': teacher_profile.gender,
                        'enrollment_date': teacher_profile.enrollment_date.isoformat() if teacher_profile.enrollment_date and hasattr(teacher_profile.enrollment_date, 'isoformat') else (teacher_profile.enrollment_date if teacher_profile.enrollment_date else None),
                        'qualification': teacher_profile.education,
                        'guardian_name': teacher_profile.guardian_name,
                        'guardian_number': teacher_profile.guardian_number,
                        'address': teacher_profile.full_address,
                        'district_id': teacher_profile.district_id,
                        'district_name': teacher_profile.district.name if teacher_profile.district else None,
                        'vidhan_sabha_id': teacher_profile.vidhan_sabha_id,
                        'vidhan_sabha_name': teacher_profile.vidhan_sabha.name if teacher_profile.vidhan_sabha else None,
                        'panchayat_id': teacher_profile.panchayat_id,
                        'panchayat_name': teacher_profile.panchayat.name if teacher_profile.panchayat else None,
                        'village_id': teacher_profile.village_id,
                        'village_name': teacher_profile.village.name if teacher_profile.village else None,
                    }
                except Teacher.DoesNotExist:
                    teacher_obj = {
                        'id': teacher_user.id,
                        'name': teacher_user.name,
                        'email': teacher_user.email,
                        'phone': teacher_user.phone_number,
                        'whatsapp': teacher_user.whats_app,
                        'image': teacher_user.picture.url if teacher_user.picture else None,
                    }
            except User.DoesNotExist:
                pass
        
        # Build regional admin object with full details
        regional_admin_obj = None
        if center.assigned_regional_admin:
            try:
                ra_user = User.objects.select_related('role', 'regional_admin').get(
                    id=center.assigned_regional_admin, status=True, role__role_code='REGIONAL_ADMIN'
                )
                try:
                    ra_profile = RegionalAdmin.objects.select_related(
                        'district', 'village'
                    ).get(user=ra_user, status=True)
                    ra_vs_rows = list(RegionalAdminVidhanSabha.objects.filter(
                        regional_admin=ra_profile, status=True, vidhan_sabha__isnull=False
                    ).select_related('vidhan_sabha').order_by('id'))
                    ra_pan_rows = list(RegionalAdminPanchayat.objects.filter(
                        regional_admin=ra_profile, status=True, panchayat__isnull=False
                    ).select_related('panchayat').order_by('id'))
                    regional_admin_obj = {
                        'id': ra_user.id,
                        'regional_admin_guid_id': ra_profile.regional_admin_guid_id,
                        'name': ra_user.name,
                        'email': ra_user.email,
                        'phone': ra_user.phone_number,
                        'whatsapp': ra_user.whats_app,
                        'image': ra_user.picture.url if ra_user.picture else None,
                        'dob': ra_profile.date_of_birth.isoformat() if ra_profile.date_of_birth and hasattr(ra_profile.date_of_birth, 'isoformat') else (ra_profile.date_of_birth if ra_profile.date_of_birth else None),
                        'age': ra_profile.age,
                        'gender': ra_profile.gender,
                        'enrollment_date': ra_profile.enrollment_date.isoformat() if ra_profile.enrollment_date and hasattr(ra_profile.enrollment_date, 'isoformat') else (ra_profile.enrollment_date if ra_profile.enrollment_date else None),
                        'address': ra_profile.full_address,
                        'district_id': ra_profile.district_id,
                        'district_name': ra_profile.district.name if ra_profile.district else None,
                        'vidhan_sabha_id': (ra_vs_rows[0].vidhan_sabha_id if ra_vs_rows else None),
                        'vidhan_sabha_name': (ra_vs_rows[0].vidhan_sabha.name if ra_vs_rows and ra_vs_rows[0].vidhan_sabha else None),
                        'vidhan_sabha_ids': [r.vidhan_sabha_id for r in ra_vs_rows],
                        'vidhan_sabha_names': [
                            r.vidhan_sabha_name or (r.vidhan_sabha.name if r.vidhan_sabha else None)
                            for r in ra_vs_rows
                        ],
                        'panchayat_id': ra_pan_rows[0].panchayat_id if ra_pan_rows else None,
                        'panchayat_name': (ra_pan_rows[0].panchayat.name if ra_pan_rows and ra_pan_rows[0].panchayat else None),
                        'panchayat_ids': [r.panchayat_id for r in ra_pan_rows],
                        'panchayat_names': [
                            r.panchayat_name or (r.panchayat.name if r.panchayat else None)
                            for r in ra_pan_rows
                        ],
                        'village_id': ra_profile.village_id,
                        'village_name': ra_profile.village.name if ra_profile.village else None,
                    }
                except RegionalAdmin.DoesNotExist:
                    regional_admin_obj = {
                        'id': ra_user.id,
                        'name': ra_user.name,
                        'email': ra_user.email,
                        'phone': ra_user.phone_number,
                        'whatsapp': ra_user.whats_app,
                        'image': ra_user.picture.url if ra_user.picture else None,
                    }
            except User.DoesNotExist:
                pass
        
        return {
            'id': center.id,
            'center_guid_id': center.center_guid_id,
            'center_name': center.center_name,
            'address': center.address,
            'latitude': float(center.latitude) if center.latitude else None,
            'longitude': float(center.longitude) if center.longitude else None,
            'location_status': center.location_status,
            'location_verified_at': center.location_verified_at.isoformat() if center.location_verified_at and hasattr(center.location_verified_at, 'isoformat') else (center.location_verified_at if center.location_verified_at else None),
            'location_verified_by': center.location_verified_by_id,
            'location_verified_by_name': name_map.get(center.location_verified_by_id),
            'assigned_teachers': center.assigned_teachers,
            'assigned_teacher_name': name_map.get(center.assigned_teachers),
            'assigned_teacher': teacher_obj,
            'assigned_regional_admin': center.assigned_regional_admin,
            'assigned_regional_admin_name': name_map.get(center.assigned_regional_admin),
            'assigned_regional_admin': regional_admin_obj,
            'student_count': student_counts.get(center.id, 0),
            'class_status': center.class_status,
            'status': 'Active' if center.status else 'Inactive',
            'district_id': center.district_id,
            'district_name': center.district.name if center.district else None,
            'vidhan_sabha_id': center.vidhan_sabha_id,
            'vidhan_sabha_name': center.vidhan_sabha.name if center.vidhan_sabha else None,
            'panchayat_id': center.panchayat_id,
            'panchayat_name': center.panchayat.name if center.panchayat else None,
            'village_id': center.village_id,
            'village_name': center.village.name if center.village else None,
            'created_by': center.created_by,
            'created_on': center.created_on.isoformat() if center.created_on and hasattr(center.created_on, 'isoformat') else (center.created_on if center.created_on else None),
            'updated_by': center.updated_by,
            'updated_on': center.updated_on.isoformat() if center.updated_on and hasattr(center.updated_on, 'isoformat') else (center.updated_on if center.updated_on else None),
            'started_date': center.started_date.isoformat() if center.started_date and hasattr(center.started_date, 'isoformat') else (center.started_date if center.started_date else None),
        }
    
    def _create_center(self, request):
        try:
            data = json.loads(request.body)
            
            center_name = (data.get('center_name') or '').strip()
            address = (data.get('address') or '').strip()
            district_id = data.get('district_id')
            vidhan_sabha_id = data.get('vidhan_sabha_id')
            panchayat_id = data.get('panchayat_id')
            village_id = data.get('village_id')
            latitude = data.get('latitude')
            longitude = data.get('longitude')
            assigned_teachers = data.get('assigned_teachers', 0)
            assigned_regional_admin = data.get('assigned_regional_admin')
            class_status = data.get('class_status', True)
            started_date = data.get('started_date')
            
            # Parse started_date if provided
            if started_date:
                try:
                    started_date = datetime.strptime(started_date, '%Y-%m-%d').date()
                except ValueError:
                    try:
                        started_date = datetime.fromisoformat(started_date.replace('Z', '+00:00')).date()
                    except ValueError:
                        started_date = None
            
            if not center_name:
                return JsonResponse({'detail': 'Center name is required'}, status=400)
            if not address:
                return JsonResponse({'detail': 'Address is required'}, status=400)
            if not district_id:
                return JsonResponse({'detail': 'District is required'}, status=400)
            if not vidhan_sabha_id:
                return JsonResponse({'detail': 'Vidhan Sabha is required'}, status=400)
            if not panchayat_id:
                return JsonResponse({'detail': 'Panchayat is required'}, status=400)
            if not village_id:
                return JsonResponse({'detail': 'Village is required'}, status=400)
            
            # Transform data to PascalCase format expected by the web center helper
            center_data = {
                'CenterName': center_name,
                'Address': address,
                'DistrictId': district_id,
                'VidhanSabhaId': vidhan_sabha_id,
                'PanchayatId': panchayat_id,
                'VillageId': village_id,
                'Latitude': latitude,
                'Longitude': longitude,
                'AssignedTeachers': assigned_teachers if assigned_teachers else 0,
                'AssignedRegionalAdmin': assigned_regional_admin,
                'StartedDate': started_date,
                'ClassStatus': class_status
            }
            
            # Call web-app-specific save helper (Id=0 means create new)
            center_data['Id'] = 0
            center = save_center_web(center_data, request)
            
            if not center:
                return JsonResponse({'detail': 'Failed to create center'}, status=500)
            
            # Log activity
            log_web_activity(request, 'CREATE', 'Centre', record_id=center.id, record_name=center.center_name)
            
            name_map = self._get_user_names_map([
                center.assigned_regional_admin, center.assigned_teachers
            ])
            student_counts = self._get_student_counts_map([center.id])
            response_data = self._serialize_center(center, name_map, student_counts)
            response_data['message'] = 'Center created successfully'
            return JsonResponse(response_data, status=201)
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            logger.error(f"Create center error: {str(e)}")
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _update_center(self, request):
        try:
            data = json.loads(request.body)
            center_id = data.get('id')
            
            if not center_id:
                return JsonResponse({'detail': 'ID is required'}, status=400)
            
            # Check if user has access to this center
            accessible_center_ids = get_user_accessible_center_ids(request)
            if accessible_center_ids is not None and int(center_id) not in accessible_center_ids:
                return JsonResponse({'detail': 'Permission denied'}, status=403)
            
            # Transform data to PascalCase format expected by save_center helper
            center_data = {'Id': center_id}
            
            # Only include fields that are provided
            if 'center_name' in data and data['center_name'] is not None:
                center_data['CenterName'] = data['center_name'].strip()
            if 'address' in data and data['address'] is not None:
                center_data['Address'] = data['address'].strip()
            if 'district_id' in data and data['district_id'] is not None:
                center_data['DistrictId'] = data['district_id']
            if 'vidhan_sabha_id' in data and data['vidhan_sabha_id'] is not None:
                center_data['VidhanSabhaId'] = data['vidhan_sabha_id']
            if 'panchayat_id' in data and data['panchayat_id'] is not None:
                center_data['PanchayatId'] = data['panchayat_id']
            if 'village_id' in data and data['village_id'] is not None:
                center_data['VillageId'] = data['village_id']
            if 'latitude' in data and data['latitude'] is not None:
                center_data['Latitude'] = data['latitude']
            if 'longitude' in data and data['longitude'] is not None:
                center_data['Longitude'] = data['longitude']
            # Assignable fields: key presence means "apply" - an
            # explicit null unassigns the current assignee.
            if 'assigned_teachers' in data:
                center_data['AssignedTeachers'] = data['assigned_teachers']
            if 'assigned_regional_admin' in data:
                center_data['AssignedRegionalAdmin'] = data['assigned_regional_admin']
            if 'started_date' in data and data['started_date'] is not None:
                started_date = data['started_date']
                if isinstance(started_date, str):
                    try:
                        started_date = datetime.strptime(started_date, '%Y-%m-%d').date()
                    except ValueError:
                        try:
                            started_date = datetime.fromisoformat(started_date.replace('Z', '+00:00')).date()
                        except ValueError:
                            started_date = None
                center_data['StartedDate'] = started_date
            if 'class_status' in data and data['class_status'] is not None:
                center_data['ClassStatus'] = data['class_status']
            # Handle status field (activate/deactivate centre)
            if 'status' in data and data['status'] is not None:
                center_data['Status'] = data['status']
            
            # Call web-app-specific save helper
            center = save_center_web(center_data, request)
            
            if not center:
                return JsonResponse({'detail': 'Center not found or failed to update'}, status=404)
            
            # Log activity
            log_web_activity(request, 'UPDATE', 'Centre', record_id=center.id, record_name=center.center_name)
            
            name_map = self._get_user_names_map([
                center.assigned_regional_admin, center.assigned_teachers
            ])
            student_counts = self._get_student_counts_map([center.id])
            response_data = self._serialize_center(center, name_map, student_counts)
            response_data['message'] = 'Center updated successfully'
            return JsonResponse(response_data, status=200)
        except json.JSONDecodeError:
            return JsonResponse({'detail': 'Invalid JSON'}, status=400)
        except Exception as e:
            logger.error(f"Update center error: {str(e)}")
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _delete_center(self, request):
        try:
            center_id = request.GET.get('id')
            if not center_id:
                try:
                    data = json.loads(request.body)
                    center_id = data.get('id')
                except:
                    pass
            
            if not center_id:
                return JsonResponse({'detail': 'Center ID is required'}, status=400)
            
            # Check if user has access to this center
            accessible_center_ids = get_user_accessible_center_ids(request)
            if accessible_center_ids is not None and int(center_id) not in accessible_center_ids:
                return JsonResponse({'detail': 'Permission denied'}, status=403)
            
            try:
                center = Center.objects.get(id=center_id, status=True)
            except Center.DoesNotExist:
                return JsonResponse({'detail': 'Center not found'}, status=404)
            
            center_name = center.center_name
            center.status = False
            center.updated_by = request.web_user.get('user_id')
            center.updated_on = datetime.now()
            center.save(update_fields=['status', 'updated_by', 'updated_on'])
            
            # Deactivate all students in this center
            user_id = request.web_user.get('user_id')
            Student.objects.filter(center_id=center_id, status=True).update(
                status=False,
                updated_on=datetime.now(),
                updated_by=user_id
            )
            
            # Log activity
            log_web_activity(request, 'DELETE', 'Centre', record_id=center.id, record_name=center_name)
            
            return JsonResponse({'detail': 'Center deactivated successfully'})
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)
    
    def _activate_center(self, request):
        """Activate a deactivated centre - only activates the centre, nothing else."""
        try:
            center_id = request.GET.get('id')
            if not center_id:
                try:
                    data = json.loads(request.body)
                    center_id = data.get('id')
                except:
                    pass
            
            if not center_id:
                return JsonResponse({'detail': 'Center ID is required'}, status=400)
            
            # Check if user has access to this center
            accessible_center_ids = get_user_accessible_center_ids(request)
            if accessible_center_ids is not None and int(center_id) not in accessible_center_ids:
                return JsonResponse({'detail': 'Permission denied'}, status=403)
            
            try:
                center = Center.objects.get(id=center_id, status=False)
            except Center.DoesNotExist:
                return JsonResponse({'detail': 'Inactive centre not found'}, status=404)
            
            center_name = center.center_name
            center.status = True
            center.updated_by = request.web_user.get('user_id')
            center.updated_on = datetime.now()
            center.save(update_fields=['status', 'updated_by', 'updated_on'])
            
            # Log activity
            log_web_activity(request, 'ACTIVATE', 'Centre', record_id=center.id, record_name=center_name)
            
            return JsonResponse({'detail': 'Center activated successfully'})
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


# ============================================================
# Class Activity Report View
# ============================================================

class ClassActivityReportView(PermissionRequiredMixin, View):
    """Class Activity Log Report - shows all class lifecycle events"""
    template_name = 'esswebapp/pages/attendance/class-activity-report.html'
    required_module = 'attendance'
    
    def get(self, request):
        # Check if it's an AJAX request for JSON data
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            action = request.GET.get('action')
            if action == 'list':
                return self._get_activity_logs_api(request)
        
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})
    
    def _get_activity_logs_api(self, request):
        """Get paginated class activity logs with filters"""
        log_web_activity(request, 'VIEW', 'ClassActivityReport', data=dict(request.GET))
        
        # Pagination
        page = int(request.GET.get('page', 1))
        page_size = int(request.GET.get('page_size', 25))
        
        # Filters
        filters = {
            'start_date': request.GET.get('start_date'),
            'end_date': request.GET.get('end_date'),
            'center_id': request.GET.get('center_id'),
            'teacher_id': request.GET.get('teacher_id'),
            'action_type': request.GET.get('action_type'),
            'status': request.GET.get('status'),
            'search': request.GET.get('search', '').strip(),
        }
        
        data = get_class_activity_logs_data(request, filters, page, page_size)
        return JsonResponse(data)
    

    
        """Get teachers for filter dropdown"""
        log_web_activity(request, 'VIEW', 'ClassActivityReport', data=dict(request.GET))
        
        accessible_center_ids = get_user_accessible_center_ids(request)
        
        teachers_qs = Teacher.objects.filter(status=True).select_related('user', 'center')
        if accessible_center_ids is not None:
            teachers_qs = teachers_qs.filter(center_id__in=accessible_center_ids)
        
        teachers = teachers_qs.values(
            'id', 'user__name', 'user__phone_number', 'center_id', 'center__center_name', 'teacher_guid_id'
        ).order_by('user__name')
        
        return JsonResponse({'results': list(teachers)})

# ============================================================
# Holidays View (Academic + Center holidays)
# ============================================================

class AcademicHolidaysView(PermissionRequiredMixin, View):
    """Holidays management page + API.

    The Holidays table holds BOTH kinds of holidays:
    - academic holidays (academic_holiday=1): global, for ALL
      centers (center_id NULL)
    - center holidays (academic_holiday=0): for a specific center
      (center_id set)
    Listing shows both; filters: type (academic/center), center,
    year, status, search.
    """
    template_name = 'esswebapp/pages/academic-holidays.html'
    required_module = 'centres'  # Reuse centres permission for now

    def get(self, request):
        # Check if it's an AJAX request for JSON data
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            action = request.GET.get('action')
            if action == 'list':
                return self._list_holidays_api(request)
            elif action == 'get':
                return self._get_holiday_api(request)
            elif action == 'centers':
                return self._centers_api(request)
            elif action == 'years':
                return self._get_years_api(request)

        return render(request, self.template_name, {'user': get_user_json(request.web_user)})

    def post(self, request):
        """Create or update holiday"""
        if request.headers.get('X-Requested-With') != 'XMLHttpRequest':
            return JsonResponse({'detail': 'Invalid request'}, status=400)

        # Action may arrive in the POST body (create/update forms) or
        # in the query string (delete - apiCall always appends it there)
        action = request.POST.get('action') or request.GET.get('action')
        if action == 'create':
            return self._create_holiday_api(request)
        elif action == 'update':
            return self._update_holiday_api(request)
        elif action == 'delete':
            return self._delete_holiday_api(request)

        return JsonResponse({'detail': 'Invalid action'}, status=400)

    def _list_holidays_api(self, request):
        """Get paginated list of holidays (academic + center) with filters"""
        log_web_activity(request, 'VIEW', 'Holidays', data=dict(request.GET))

        try:
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', PAGE_SIZE))
            search = request.GET.get('search', '').strip().lower()
            holiday_type = request.GET.get('holiday_type', '').strip().lower()  # '', 'academic', 'center'
            center_id = request.GET.get('center_id', '').strip()
            status_param = request.GET.get('status', '').strip().lower()
            filter_year = request.GET.get('filter_year', '').strip()

            # RBAC: Determine accessible centers based on user role
            # web_user is set by PermissionRequiredMixin.dispatch() from session
            web_user = getattr(request, 'web_user', None)
            allowed_center_ids = None
            if web_user:
                role_code = web_user.get('role_code')
                user_id = web_user.get('user_id')
                if role_code == 'SUPER_ADMIN':
                    allowed_center_ids = None  # All centers
                elif role_code == 'REGIONAL_ADMIN':
                    # RegionalAdmin sees academic holidays (global) + their assigned centers
                    allowed_center_ids = list(Center.objects.filter(status=True, assigned_regional_admin=user_id).values_list('id', flat=True))
                elif role_code == 'TEACHER':
                    # Teacher sees academic holidays + their assigned center
                    allowed_center_ids = list(Center.objects.filter(assigned_teachers=user_id, status=True).values_list('id', flat=True))
            
            # NOTE: do NOT hard-filter status=True here - 'All' must show
            # both active and inactive holidays.
            queryset = Holidays.objects.all().prefetch_related(
                Prefetch('holiday_centers', queryset=HolidayCenter.objects.filter(status=True).select_related('center'))
            ).order_by('-start_date')

            # Apply RBAC filtering
            if allowed_center_ids is not None:
                # RegionalAdmin/Teacher: show academic holidays (global) + center holidays in allowed centers
                queryset = queryset.filter(
                    Q(academic_holiday=True) | 
                    Q(holiday_centers__center_id__in=allowed_center_ids)
                ).distinct()

            # Type filter: academic (global, all centers) vs center-specific
            if holiday_type == 'academic':
                queryset = queryset.filter(academic_holiday=True)
            elif holiday_type == 'center':
                queryset = queryset.filter(academic_holiday=False)

            # Center filter - join through HolidayCenter junction
            if center_id:
                queryset = queryset.filter(holiday_centers__center_id=int(center_id)).distinct()

            # Status filter: '' = all, 'true' = active only, 'false' = inactive only
            if status_param in ('true', '1'):
                queryset = queryset.filter(status=True)
            elif status_param in ('false', '0'):
                queryset = queryset.filter(status=False)

            # Year filter (calendar year of start_date); default to the
            # current year's holidays when nothing is chosen.
            try:
                if filter_year:
                    queryset = queryset.filter(start_date__year=int(filter_year))
                else:
                    queryset = queryset.filter(start_date__year=datetime.now().year)
            except (ValueError, TypeError):
                return JsonResponse({'detail': 'Invalid year filter'}, status=400)

            # Apply search - include center names via HolidayCenter
            if search:
                queryset = queryset.filter(
                    Q(name__icontains=search) |
                    Q(description__icontains=search) |
                    Q(holiday_centers__center__center_name__icontains=search)
                ).distinct()

            total = queryset.count()
            total_pages = (total + page_size - 1) // page_size

            start = (page - 1) * page_size
            end = start + page_size

            holidays_page = list(queryset[start:end])

            items = []
            for h in holidays_page:
                # Build centers list - filter by allowed_center_ids for RBAC
                if h.academic_holiday:
                    centers_list = []
                    center_id = None
                    center_name = 'All Centers'
                else:
                    if allowed_center_ids is not None:
                        # RegionalAdmin/Teacher: only show centers they have access to
                        centers_list = [
                            {'id': hc.center_id, 'name': hc.center.center_name}
                            for hc in h.holiday_centers.filter(status=True, center_id__in=allowed_center_ids).select_related('center').all()
                        ]
                    else:
                        # SuperAdmin: show all centers
                        centers_list = [
                            {'id': hc.center_id, 'name': hc.center.center_name}
                            for hc in h.holiday_centers.filter(status=True).select_related('center').all()
                        ]
                    # For backward compatibility: use first center
                    center_id = centers_list[0]['id'] if centers_list else None
                    center_name = centers_list[0]['name'] if centers_list else None
                items.append({
                    'id': h.id,
                    'name': h.name,
                    'description': h.description,
                    'academic_holiday': bool(h.academic_holiday),
                    'centers': centers_list,
                    'center_id': center_id,
                    'center_name': center_name,
                    'start_date': h.start_date.isoformat() if h.start_date else None,
                    'end_date': h.end_date.isoformat() if h.end_date else None,
                    'created_on': h.created_on.isoformat() if h.created_on else None,
                    'created_by': h.created_by,
                    'status': bool(h.status),
                })

            return JsonResponse({
                'results': items,
                'count': total,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _get_holiday_api(self, request):
        """Get a single holiday by ID"""
        try:
            holiday_id = request.GET.get('id')
            if not holiday_id:
                return JsonResponse({'detail': 'Holiday ID required'}, status=400)

            holiday = Holidays.objects.get(id=holiday_id)

            # Build centers list
            if holiday.academic_holiday:
                centers_list = []
                center_id = None
                center_name = 'All Centers'
            else:
                centers_list = [
                    {'id': hc.center_id, 'name': hc.center.center_name}
                    for hc in holiday.holiday_centers.filter(status=True).select_related('center').all()
                ]
                # For backward compatibility: use first center
                center_id = centers_list[0]['id'] if centers_list else None
                center_name = centers_list[0]['name'] if centers_list else None

            return JsonResponse({
                'id': holiday.id,
                'name': holiday.name,
                'description': holiday.description,
                'academic_holiday': bool(holiday.academic_holiday),
                'centers': centers_list,
                'center_id': center_id,
                'center_name': center_name,
                'start_date': holiday.start_date.isoformat() if holiday.start_date else None,
                'end_date': holiday.end_date.isoformat() if holiday.end_date else None,
                'status': holiday.status,
                'created_on': holiday.created_on.isoformat() if holiday.created_on else None,
                'created_by': holiday.created_by,
            })
        except Holidays.DoesNotExist:
            return JsonResponse({'detail': 'Holiday not found'}, status=404)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _parse_holiday_form(self, request):
        """Parse + validate the add/edit form. Returns dict or raises ValueError."""
        name = request.POST.get('name', '').strip()
        start_date_str = request.POST.get('start_date', '').strip()
        if not name:
            raise ValueError('Holiday name is required')
        if not start_date_str:
            raise ValueError('Start date is required')

        academic_holiday = request.POST.get('academic_holiday', '').strip().lower() == 'true'
        # Multi-select: comma-separated center ids (one Holidays row
        # is created per selected center, like APIS SaveHolidays)
        center_ids = []
        raw_center = request.POST.get('center_id', '').strip()
        if raw_center:
            center_ids = [int(x.strip()) for x in raw_center.split(',') if x.strip()]
        if academic_holiday:
            # Academic holiday: global for all centers
            center_ids = []
        elif not center_ids:
            raise ValueError('Center is required for center holidays')
        elif Center.objects.filter(id__in=center_ids, status=True).count() != len(center_ids):
            raise ValueError('One or more centers not found')

        # RegionalAdmin scoping: only their assigned centers
        allowed = get_user_accessible_center_ids(request)
        if allowed is not None and not academic_holiday:
            not_allowed = [cid for cid in center_ids if cid not in allowed]
            if not_allowed:
                not_allowed_names = list(Center.objects.filter(id__in=not_allowed).values_list('center_name', flat=True))
                raise ValueError('You are not authorized to create holidays for center(s): ' + ', '.join(not_allowed_names))

        start_date = datetime.fromisoformat(start_date_str.replace('Z', '+00:00'))
        end_date = None
        end_date_str = request.POST.get('end_date', '').strip()
        if end_date_str:
            end_date = datetime.fromisoformat(end_date_str.replace('Z', '+00:00'))

        return {
            'name': name,
            'description': request.POST.get('description', '').strip(),
            'academic_holiday': academic_holiday,
            'center_ids': center_ids,
            'start_date': start_date,
            'end_date': end_date,
        }

    def _create_holiday_api(self, request):
        """Create a new holiday (academic = global, or center-specific)"""
        log_web_activity(request, 'CREATE', 'Holidays', data=dict(request.POST))
        try:
            data = self._parse_holiday_form(request)
            user_id = request.web_user.get('user_id')
            center_ids = data.pop('center_ids')
            
            # Create the master holiday row (no center_id field on Holidays anymore)
            holiday = Holidays.objects.create(
                **data,
                status=True,
                created_by=user_id,
                created_on=datetime.now(),
            )
            
            # For center-specific holidays, create HolidayCenter entries
            if not data['academic_holiday']:
                for cid in center_ids:
                    HolidayCenter.objects.create(
                        holiday=holiday,
                        center_id=cid,
                        created_by=user_id,
                        created_on=datetime.now(),
                    )
            
            return JsonResponse({
                'status': True,
                'message': f'Holiday created successfully for {len(center_ids)} center(s)' if center_ids else 'Academic holiday created successfully',
                'holiday_id': holiday.id,
            })
        except ValueError as e:
            return JsonResponse({'detail': str(e)}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _update_holiday_api(self, request):
        """Update an existing holiday"""
        log_web_activity(request, 'UPDATE', 'Holidays', data=dict(request.POST))
        try:
            holiday_id = request.POST.get('id')
            if not holiday_id:
                return JsonResponse({'detail': 'Holiday ID required'}, status=400)
            holiday = Holidays.objects.get(id=holiday_id)
            data = self._parse_holiday_form(request)
            center_ids = data.pop('center_ids')
            user_id = request.web_user.get('user_id')
            status_val = request.POST.get('status')
            keep_status = holiday.status if status_val is None else (status_val.lower() == 'true')

            # Update the master holiday row
            for field, value in data.items():
                setattr(holiday, field, value)
            holiday.status = keep_status
            holiday.updated_by = user_id
            holiday.updated_on = datetime.now()
            holiday.save()

            if not data['academic_holiday']:
                # Center-specific: sync HolidayCenter entries
                existing_center_ids = set(holiday.holiday_centers.filter(status=True).values_list('center_id', flat=True))
                new_center_ids = set(center_ids)

                # Remove centers no longer in list (soft delete)
                to_remove = existing_center_ids - new_center_ids
                if to_remove:
                    HolidayCenter.objects.filter(holiday=holiday, center_id__in=to_remove).update(
                        status=False,
                        updated_by=user_id,
                        updated_on=datetime.now()
                    )

                # Add new centers - check for soft-deleted entries to re-activate instead of creating duplicates
                to_add = new_center_ids - existing_center_ids
                for cid in to_add:
                    # Check if there's a soft-deleted entry to re-activate
                    existing_inactive = HolidayCenter.objects.filter(
                        holiday=holiday, center_id=cid, status=False
                    ).first()
                    if existing_inactive:
                        # Re-activate the existing entry
                        existing_inactive.status = True
                        existing_inactive.updated_by = user_id
                        existing_inactive.updated_on = datetime.now()
                        existing_inactive.save()
                    else:
                        # Create new entry
                        HolidayCenter.objects.create(
                            holiday=holiday,
                            center_id=cid,
                            created_by=user_id,
                            created_on=datetime.now(),
                        )

            return JsonResponse({'status': True, 'message': 'Holiday updated successfully'})
        except Holidays.DoesNotExist:
            return JsonResponse({'detail': 'Holiday not found'}, status=404)
        except ValueError as e:
            return JsonResponse({'detail': str(e)}, status=400)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _delete_holiday_api(self, request):
        """Soft delete a holiday (marks master row and all HolidayCenter entries inactive)"""
        log_web_activity(request, 'DELETE', 'Holidays', data=dict(request.POST))
        try:
            holiday_id = request.POST.get('id')
            if not holiday_id:
                return JsonResponse({'detail': 'Holiday ID required'}, status=400)
            holiday = Holidays.objects.get(id=holiday_id)
            
            # RegionalAdmin scoping: only their assigned centers
            user_id = request.web_user.get('user_id')
            role_code = request.web_user.get('role_code')
            if role_code == 'REGIONAL_ADMIN':
                allowed_center_ids = get_regional_admin_allowed_center_ids(user_id)
                authorized, error_msg, not_allowed = check_holiday_authorization_for_regional_admin(holiday, allowed_center_ids)
                if not authorized:
                    return JsonResponse({'detail': error_msg}, status=403)
            elif role_code != 'SUPER_ADMIN':
                # Teachers and other roles cannot delete holidays
                return JsonResponse({'detail': 'Only SuperAdmin or RegionalAdmin can delete holidays'}, status=403)
            
            holiday.status = False
            holiday.updated_by = user_id
            holiday.updated_on = datetime.now()
            holiday.save()
            # Also soft-delete related HolidayCenter entries
            HolidayCenter.objects.filter(holiday=holiday).update(
                status=False,
                updated_by=user_id,
                updated_on=datetime.now()
            )
            return JsonResponse({'status': True, 'message': 'Holiday deleted successfully'})
        except Holidays.DoesNotExist:
            return JsonResponse({'detail': 'Holiday not found'}, status=404)
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _centers_api(self, request):
        """Centers for the center filter dropdown (RBAC-scoped)."""
        try:
            qs = get_user_accessible_centers_queryset(request).order_by('center_name')
            return JsonResponse({'results': [
                {'id': c.id, 'center_name': c.center_name} for c in qs
            ]})
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _get_years_api(self, request):
        """Get distinct calendar years (from start_date) for the year filter
        dropdown. Years are single years like 2025, 2026."""
        try:
            years = list(
                Holidays.objects.filter(status=True).annotate(year=ExtractYear('start_date'))
                .values_list('year', flat=True).distinct().order_by('-year')
            )
            years = [y for y in years if y]
            current_year = datetime.now().year
            if current_year not in years:
                years.append(current_year)
                years.sort(reverse=True)
            return JsonResponse({'results': years})
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


# ============================================================
# Teacher Leaves (Leave Approval) View
# ============================================================

class TeacherLeavesView(PermissionRequiredMixin, View):
    """Teacher leave applications list + approve/reject for
    SuperAdmin / RegionalAdmin. Approve/Reject buttons are shown
    only for leaves whose approval_status is 2 (Pending - continuous
    working days > TEACHERS_MAXIMUM_ALLOWED_HOLIDAYS)."""
    template_name = 'esswebapp/pages/teacher-leaves.html'
    required_module = 'centres'

    def get(self, request):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            action = request.GET.get('action')
            if action == 'list':
                return self._list_leaves_api(request)
            elif action == 'centers':
                return self._centers_api(request)
            elif action == 'teachers':
                return self._teachers_api(request)
        return render(request, self.template_name, {'user': get_user_json(request.web_user)})

    def post(self, request):
        if request.headers.get('X-Requested-With') != 'XMLHttpRequest':
            return JsonResponse({'detail': 'Invalid request'}, status=400)
        action = request.POST.get('action') or request.GET.get('action')
        if action in ('approve', 'reject'):
            return self._approve_reject_api(request, action)
        return JsonResponse({'detail': 'Invalid action'}, status=400)

    def _list_leaves_api(self, request):
        try:
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', 50))
            center_id = request.GET.get('center', '').strip()
            teacher_id = request.GET.get('teacher', '').strip()
            approval_status = request.GET.get('approval_status', '').strip().lower()
            search = request.GET.get('search', '').strip()
            # Calendar filter on StartDate; defaults to the current
            # month so one month of leaves shows by default.
            start_date = request.GET.get('start_date', '').strip()
            end_date = request.GET.get('end_date', '').strip()
            if request.GET.get('start_date') is None and request.GET.get('end_date') is None:
                today = datetime.now().date()
                first = today.replace(day=1)
                if today.month == 12:
                    nxt = today.replace(year=today.year + 1, month=1, day=1)
                else:
                    nxt = today.replace(month=today.month + 1, day=1)
                start_date = first.isoformat()
                end_date = (nxt - timedelta(days=1)).isoformat()
            try:
                start_date_obj = datetime.strptime(start_date, '%Y-%m-%d').date() if start_date else None
                end_date_obj = datetime.strptime(end_date, '%Y-%m-%d').date() if end_date else None
            except ValueError:
                return JsonResponse({'detail': 'Invalid date filter'}, status=400)
            if start_date_obj and end_date_obj and start_date_obj > end_date_obj:
                return JsonResponse({'detail': 'Start date must be before end date'}, status=400)

            leaves = get_teacher_leaves(
                center_id=int(center_id) if center_id else None,
                teacher_id=int(teacher_id) if teacher_id else None,
                approval_status=approval_status or None,
                search=search,
                allowed_center_ids=get_user_accessible_center_ids(request),  # existing helper: None=all (SuperAdmin), assigned ids (RegionalAdmin)
                start_date=start_date_obj,
                end_date=end_date_obj,
            )
            print(f"Leaves fetched: {len(leaves)}")
            # Recount continuous working days live so the UI always
            # reflects Sat/Sun + AcademicHoliday exclusions.
            for leaf in leaves:
                leaf['ContinuousDays'] = count_continuous_working_days(leaf.get('StartDate'), leaf.get('EndDate'))

            total = len(leaves)
            total_pages = (total + page_size - 1) // page_size if total else 0
            start = (page - 1) * page_size
            page_leaves = leaves[start:start + page_size]

            items = []
            for leaf in page_leaves:
                items.append({
                    'id': leaf['Id'],
                    'name': leaf['Name'],
                    'description': leaf['Description'],
                    'teacher_name': leaf['TeacherName'],
                    'center_name': leaf['CenterName'],
                    'center_id': leaf['CenterId'],
                    'start_date': leaf['StartDate'].isoformat() if leaf['StartDate'] else None,
                    'end_date': leaf['EndDate'].isoformat() if leaf['EndDate'] else None,
                    'approval_status': leaf['ApprovalStatus'],
                    'continuous_days': leaf['ContinuousDays'],
                    'approved_by_name': (User.objects.filter(id=leaf['ApprovedBy']).first().name if leaf.get('ApprovedBy') else None),
                    'status': leaf['Status'],
                    'created_on': leaf['CreatedOn'].isoformat() if leaf['CreatedOn'] else None,
                })
            return JsonResponse({
                'results': items, 'count': total, 'page': page,
                'page_size': page_size, 'total_pages': total_pages,
                # Echo the date range the server actually filtered on
                # (including the current-month default) so the UI can
                # populate the calendar inputs to match the data shown.
                'applied_start_date': start_date,
                'applied_end_date': end_date,
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)

    def _centers_api(self, request):
        centers = Center.objects.filter(status=True).order_by('center_name')
        allowed = get_user_accessible_center_ids(request)
        if allowed is not None:
            centers = centers.filter(id__in=allowed)
        return JsonResponse({'results': [{'id': c.id, 'name': c.center_name} for c in centers]})

    def _teachers_api(self, request):
        teachers = Teacher.objects.filter(status=True).select_related('user').order_by('user__name')
        allowed = get_user_accessible_center_ids(request)
        if allowed is not None:
            teachers = teachers.filter(center_id__in=allowed)
        # Value is the User table id (same id stored in CreatedBy
        # on TeacherLeaves and carried in the token) - not the
        # Teacher table id.
        return JsonResponse({'results': [
            {'id': t.user_id, 'name': t.user.name if t.user else str(t.user_id)}
            for t in teachers if t.user_id
        ]})

    def _approve_reject_api(self, request, action):
        try:
            holiday_id = request.POST.get('id') or request.GET.get('id')
            if not holiday_id:
                return JsonResponse({'detail': 'Holiday ID required'}, status=400)
            # Approval decision arrives from the UI as an integer code.
            approval_status = request.POST.get('approvalStatus') or request.GET.get('approvalStatus')
            if approval_status is None:
                approval_status = {'approve': 1, 'reject': 3}.get(action)
            approval_status = normalize_approval_status(approval_status)
            allowed = get_user_accessible_center_ids(request)
            if allowed is not None:
                leave = TeacherLeaves.objects.filter(id=holiday_id, center_id__in=allowed, status=True).first()
                if not leave:
                    return JsonResponse({'detail': 'Holiday not found in your assigned centers'}, status=404)
            result = approve_reject_teacher_leave(int(holiday_id), approval_status, updated_by=request.web_user.get('user_id'))
            if result is None or 'error' in (result or {}):
                return JsonResponse({'detail': (result or {}).get('error', 'Holiday not found')}, status=400)
            return JsonResponse({
                'status': True,
                'message': ('Leave approved successfully' if action == 'approve' else 'Leave rejected successfully'),
                'approval_status': result['approval_status'],
            })
        except Exception as e:
            return JsonResponse({'detail': str(e)}, status=500)


def send_daily_class_report(target_date=None, recipients=None):
    """Send the daily class attendance summary as an HTML email.

    Args:
        target_date: date object (defaults to today)
        recipients: list of email addresses (defaults to env-configured recipients)
    """
    # Use the dedicated scheduler logger
    report_logger = logging.getLogger(DAILY_CLASS_REPORT_SCHEDULE_LOGGER_NAME)
    
    if target_date is None:
        target_date = date.today()
    
    # Parse email recipients - env vars hold comma-separated addresses.
    def parse_addresses(value):
        if value is None:
            return []
        if isinstance(value, str):
            value = value.split(',')
        return [e.strip() for e in value if e and e.strip()]

    if recipients is None:
        to_emails = parse_addresses(DAILY_CLASS_REPORT_TO_EMAILS)
        cc_emails = parse_addresses(DAILY_CLASS_REPORT_CC_EMAILS)
    else:
        to_emails = parse_addresses(recipients)
        cc_emails = []
    
    report_logger.info(f"Generating daily class summary for {target_date}")
    
    try:
        # Create a mock request to reuse _get_class_log_summary_api logic
        # This ensures the report data matches the UI exactly
        factory = RequestFactory()
        request = factory.get(
            f'/attendance/class-logs/?action=summary&date={target_date}',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        
        # Add session middleware
        middleware = SessionMiddleware(lambda req: None)
        middleware.process_request(request)
        request.session.save()
        
        # SuperAdmin session (no center restrictions)
        request.session['user'] = {
            'user_id': 1,
            'role_code': 'SUPER_ADMIN',
            'name': 'System'
        }
        request.session.save()
        request.web_user = {'user_id': 1, 'role_code': 'SUPER_ADMIN', 'name': 'System'}
        
        # Call the existing summary API logic (same module)
        view = ClassAttendanceLogsView()
        response = view._get_class_log_summary_api(request)
        summary_data = json.loads(response.content)

        report_logger.info(f"Summary data retrieved: {summary_data}")
        
        # Use the counts returned directly by the summary API.
        center_metrics = [
            ('Total Centers', summary_data.get('total', 0)),
            ('Class Started', summary_data.get('in_progress', 0)),
            ('Class Ended', summary_data.get('completed', 0)),
            ('Class Completed (No Attendance)', summary_data.get('completed_no_attendance', 0)),
            ('Class Not Started', summary_data.get('not_started', 0)),
        ]
        student_metrics = [
            ('Total Students(All Centers)', summary_data.get('total_students', 0)),
            (
                'Total Student (From Class Started Centers)',
                summary_data.get('total_present', 0) + summary_data.get('total_absent', 0),
            ),
            ('Total Present (From Class Started Centers)', summary_data.get('total_present', 0)),
            ('Total Absent (From Class Started Centers)', summary_data.get('total_absent', 0)),
        ]

        # Send email
        subject = f'Daily Class Attendance Summary - {target_date.strftime("%Y-%m-%d")}'

        def metric_rows(metrics):
            return ''.join(
                f'<tr style="background-color: #E2EFDA;"><td style="padding: 8px; border: 1px solid #ddd;"><strong>{m}</strong></td><td style="padding: 8px; border: 1px solid #ddd; text-align: center;"><strong>{c}</strong></td></tr>'
                for m, c in metrics
            )

        center_metrics_html = metric_rows(center_metrics)
        student_metrics_html = metric_rows(student_metrics)

        body = f"""
        <html>
        <body>
            <p>Dear Team,</p>
            <p>Please find below the daily class attendance summary for <strong>{target_date.strftime("%Y-%m-%d")}</strong>.</p>
            <p><strong>Centers</strong></p>
            <table style="border-collapse: collapse; width: 50%; margin-bottom: 20px;">
                <tr style="background-color: #4472C4; color: white;">
                    <th style="padding: 10px; border: 1px solid #ddd;">Metric</th>
                    <th style="padding: 10px; border: 1px solid #ddd; text-align: center;">Count</th>
                </tr>
                {center_metrics_html}
            </table>
            <p><strong>Students</strong></p>
            <table style="border-collapse: collapse; width: 50%; margin-bottom: 20px;">
                <tr style="background-color: #4472C4; color: white;">
                    <th style="padding: 10px; border: 1px solid #ddd;">Metric</th>
                    <th style="padding: 10px; border: 1px solid #ddd; text-align: center;">Count</th>
                </tr>
                {student_metrics_html}
            </table>
            <br>
            <p>Thanks & Regards<br>
            <strong>EkSeSreshtha System</strong></p>
        </body>
        </html>
        """
        
        email = EmailMessage(
            subject=subject,
            body=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=to_emails,
            cc=cc_emails,
        )
        email.content_subtype = 'html'
        email.send()
        all_recipients = to_emails + cc_emails
        report_logger.info(f"Daily class summary email sent to {', '.join(all_recipients)} for {target_date}")

    except Exception as e:
        report_logger.error(f"Failed to send daily class summary: {e}", exc_info=True)
        raise

