import os
import tempfile
from datetime import datetime

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from django.conf import settings
from django.db import transaction

from .models import Employee, UploadedFile, AttendanceRecord, MonthlySummary
from .parser import parse_attendance_file, compute_monthly_summary
from .serializers import (
    UploadResponseSerializer,
    MonthlySummarySerializer,
    AttendanceRecordSerializer,
    EmployeeSerializer,
    UploadedFileSerializer,
)


class UploadAttendanceView(APIView):
    """
    POST /api/upload/
    Accepts multipart/form-data with:
      • file        – XLS / XLSX / CSV biometric export  (required)
      • gross_salary – monthly gross salary per employee (optional, default 0)

    Parses the file, saves all data to PostgreSQL, returns full summary.
    """

    def post(self, request):
        uploaded = request.FILES.get('file')
        if not uploaded:
            return Response({'error': 'No file provided.'}, status=status.HTTP_400_BAD_REQUEST)

        gross_salary = float(request.data.get('gross_salary', 0))

        # Save file to a temp location so xlrd/pandas can read it
        suffix = os.path.splitext(uploaded.name)[1]
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            for chunk in uploaded.chunks():
                tmp.write(chunk)
            tmp_path = tmp.name

        try:
            parsed = parse_attendance_file(tmp_path)
        except Exception as e:
            return Response({'error': f'Parse error: {str(e)}'}, status=status.HTTP_400_BAD_REQUEST)
        finally:
            import gc
            gc.collect()
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass




        if not parsed['employees']:
            return Response({'error': 'No employee data found in file.'}, status=status.HTTP_400_BAD_REQUEST)

        month_year = ''
        if parsed['period_from']:
            month_year = parsed['period_from'].strftime('%B %Y')

        with transaction.atomic():
            # 1. Create UploadedFile record
            upload_obj = UploadedFile.objects.create(
                file_name   = uploaded.name,
                period_from = parsed['period_from'],
                period_to   = parsed['period_to'],
                status      = 'processed',
            )

            records_created = 0
            summary_objects = []

            for emp_data in parsed['employees']:
                # 2. Get or create Employee
                employee, _ = Employee.objects.get_or_create(
                    employee_no=emp_data['employee_no'],
                    defaults={'name': emp_data['name']},
                )
                if employee.name != emp_data['name']:
                    employee.name = emp_data['name']
                    employee.save()

                # ── Keep old data — each upload is stored separately by upload_id ──
                # 3. Create AttendanceRecord for each day
                for day_num, day in emp_data['days'].items():
                    if not parsed['period_from']:
                        continue
                    try:
                        rec_date = parsed['period_from'].replace(day=day_num)
                    except ValueError:
                        continue

                    from datetime import time as time_type
                    def to_time(t_str):
                        if not t_str:
                            return None
                        try:
                            return datetime.strptime(t_str, '%H:%M').time()
                        except Exception:
                            return None

                    raw_punches_list = day.get('raw_punches', [])
                    raw_punches_str = "\n".join(raw_punches_list) if isinstance(raw_punches_list, list) else (raw_punches_list or "")

                    sessions = day.get('sessions', [])
                    session_strs = []
                    for s in sessions:
                        dur = s.get('duration_mins', 0)
                        h = dur // 60
                        m = dur % 60
                        session_strs.append(f"{s['in']} -> {s['out']} ({h}h{m}m)")
                    
                    if len(raw_punches_list) % 2 != 0 and len(raw_punches_list) > 0:
                        session_strs.append(f"{raw_punches_list[-1]} -> ?")
                        
                    check_ins_outs_str = ", ".join(session_strs) if session_strs else None

                    AttendanceRecord.objects.update_or_create(
                        employee=employee,
                        date=rec_date,
                        defaults=dict(
                            upload              = upload_obj,
                            day_of_week         = day.get('day_of_week', ''),
                            raw_punches         = raw_punches_str,
                            login_time          = to_time(day.get('login')),
                            logout_time         = to_time(day.get('logout')),
                            sessions_json       = sessions,
                            check_ins_outs      = check_ins_outs_str,
                            total_hours         = day.get('total_hours', 0),
                            billable_hours      = day.get('billable_hours', 0),
                            break_deducted_mins = day.get('break_deducted_mins', 0),
                            overtime_hours      = day.get('overtime_hours', 0),
                            status              = day.get('status', 'absent'),
                            is_overnight        = day.get('is_overnight', False),
                        ),
                    )
                    records_created += 1

                # 4. Compute and save MonthlySummary
                summary_data = compute_monthly_summary(emp_data['days'], gross_salary)
                summary_obj, _ = MonthlySummary.objects.update_or_create(
                    employee=employee,
                    upload=upload_obj,
                    defaults=dict(
                        month_year          = month_year,
                        **summary_data,
                    ),
                )
                summary_objects.append(summary_obj)

        summaries_serialized = MonthlySummarySerializer(summary_objects, many=True).data

        return Response({
            'upload_id':            upload_obj.id,
            'file_name':            uploaded.name,
            'format_detected':      parsed.get('format', 'unknown'),
            'period_from':          str(parsed['period_from']) if parsed['period_from'] else None,
            'period_to':            str(parsed['period_to'])   if parsed['period_to']   else None,
            'employees_processed':  len(parsed['employees']),
            'records_created':      records_created,
            'errors':               parsed['errors'],
            'summaries':            summaries_serialized,
        }, status=status.HTTP_201_CREATED)


class EmployeeListView(APIView):
    """GET /api/employees/?upload_id=<n> — list employees, optionally filtered by upload"""

    def get(self, request):
        employees = Employee.objects.all()
        upload_id = request.query_params.get('upload_id')
        if upload_id:
            employees = employees.filter(records__upload_id=upload_id).distinct()
        return Response(EmployeeSerializer(employees, many=True).data)


class EmployeeDetailView(APIView):
    """GET /api/employees/<id>/attendance/?upload_id=<n>"""

    def get(self, request, pk):
        try:
            employee = Employee.objects.get(pk=pk)
        except Employee.DoesNotExist:
            return Response({'error': 'Employee not found'}, status=404)

        records = AttendanceRecord.objects.filter(employee=employee)
        upload_id = request.query_params.get('upload_id')
        if upload_id:
            records = records.filter(upload_id=upload_id)

        summaries = MonthlySummary.objects.filter(employee=employee)
        if upload_id:
            summaries = summaries.filter(upload_id=upload_id)

        return Response({
            'employee':  EmployeeSerializer(employee).data,
            'records':   AttendanceRecordSerializer(records, many=True).data,
            'summaries': MonthlySummarySerializer(summaries, many=True).data,
        })


class UploadsListView(APIView):
    """GET /api/uploads/ — list all uploaded files with summary counts"""

    def get(self, request):
        uploads = UploadedFile.objects.all().order_by('-uploaded_at')
        data = []
        for u in uploads:
            data.append({
                'id':           u.id,
                'file_name':    u.file_name,
                'period_from':  str(u.period_from) if u.period_from else None,
                'period_to':    str(u.period_to)   if u.period_to   else None,
                'status':       u.status,
                'uploaded_at':  u.uploaded_at.strftime('%d %b %Y %H:%M'),
                'employee_count': MonthlySummary.objects.filter(upload=u).count(),
            })
        return Response(data)


class UploadDashboardView(APIView):
    """GET /api/uploads/<upload_id>/dashboard/ — full dashboard for any past upload"""

    def get(self, request, upload_id):
        try:
            upload = UploadedFile.objects.get(pk=upload_id)
        except UploadedFile.DoesNotExist:
            return Response({'error': 'Upload not found'}, status=404)

        summaries = MonthlySummary.objects.filter(upload=upload).select_related('employee')
        return Response({
            'upload_id':           upload.id,
            'file_name':           upload.file_name,
            'format_detected':     'history',
            'period_from':         str(upload.period_from) if upload.period_from else None,
            'period_to':           str(upload.period_to)   if upload.period_to   else None,
            'employees_processed': summaries.count(),
            'records_created':     AttendanceRecord.objects.filter(upload=upload).count(),
            'errors':              [],
            'summaries':           MonthlySummarySerializer(summaries, many=True).data,
        })

    def delete(self, request, upload_id):
        try:
            upload = UploadedFile.objects.get(pk=upload_id)
        except UploadedFile.DoesNotExist:
            return Response({'error': 'Upload not found'}, status=status.HTTP_404_NOT_FOUND)

        upload.delete()
        return Response({'message': 'Upload deleted successfully'}, status=status.HTTP_200_OK)


class SummaryListView(APIView):
    """GET /api/summaries/?upload_id=<n> — all summaries for an upload"""

    def get(self, request):
        summaries = MonthlySummary.objects.select_related('employee')
        upload_id = request.query_params.get('upload_id')
        if upload_id:
            summaries = summaries.filter(upload_id=upload_id)
        return Response(MonthlySummarySerializer(summaries, many=True).data)


class AttendanceRecordsView(APIView):
    """GET /api/records/?upload_id=<n>&employee_id=<n>"""

    def get(self, request):
        records = AttendanceRecord.objects.select_related('employee')
        upload_id   = request.query_params.get('upload_id')
        employee_id = request.query_params.get('employee_id')
        if upload_id:
            records = records.filter(upload_id=upload_id)
        if employee_id:
            records = records.filter(employee_id=employee_id)
        return Response(AttendanceRecordSerializer(records, many=True).data)