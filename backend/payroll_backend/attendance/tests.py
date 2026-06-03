import os
import pandas as pd
from datetime import date
from django.test import TestCase
from django.contrib.auth.models import User
from attendance.models import UploadedFile, Employee, AttendanceRecord, MonthlySummary
from attendance.parser import _parse_adaptive

class ParserAdaptiveTestCase(TestCase):
    def test_matrix_layout_parsing(self):
        # Create a mock DataFrame representing a matrix layout
        # Row 0: Metadata/headers
        # Row 1: Day numbers: Name, ID, 1, 2, 3, 4, ..., 31
        days = list(range(1, 32))
        header_row = ["Employee Name", "ID"] + days
        emp1_row = ["John Doe", "EMP001"] + ["09:00, 18:00"] * 31
        emp2_row = ["Jane Smith", "EMP002"] + ["09:00, 18:00"] * 30 + [None]
        
        df = pd.DataFrame([header_row, emp1_row, emp2_row])
        
        # Parse it with adaptive parser
        res = _parse_adaptive(df, 'xlsx', 'March_2026')
        
        # Check output structure
        self.assertEqual(len(res['employees']), 2)
        self.assertEqual(res['employees'][0]['name'], "John Doe")
        self.assertEqual(res['employees'][0]['employee_no'], "EMP001")
        self.assertEqual(res['employees'][1]['name'], "Jane Smith")
        self.assertEqual(res['employees'][1]['employee_no'], "EMP002")
        
        # Check dates
        self.assertEqual(res['period_from'], date(2026, 3, 1))
        self.assertEqual(res['period_to'], date(2026, 3, 31))

    def test_row_layout_parsing(self):
        # Create a mock DataFrame representing a tabular row layout
        # Columns: emp_id, emp_name, punch_date, time
        header_row = ["Emp ID", "Emp Name", "Date", "Punch Time"]
        row1 = ["E001", "Alice", "2026-05-01", "09:05"]
        row2 = ["E001", "Alice", "2026-05-01", "18:02"]
        row3 = ["E002", "Bob", "2026-05-02", "08:58"]
        
        df = pd.DataFrame([header_row, row1, row2, row3])
        
        # Parse it
        res = _parse_adaptive(df, 'xlsx', 'random_sheet')
        
        # Check output structure
        self.assertEqual(len(res['employees']), 2)
        
        # Sort employees by employee_no to test consistently
        employees = sorted(res['employees'], key=lambda e: e['employee_no'])
        self.assertEqual(employees[0]['employee_no'], "E001")
        self.assertEqual(employees[0]['name'], "Alice")
        self.assertEqual(employees[1]['employee_no'], "E002")
        self.assertEqual(employees[1]['name'], "Bob")

class CascadeDeleteTestCase(TestCase):
    def test_cascade_delete(self):
        # Create models
        upload = UploadedFile.objects.create(
            file_name="test_upload.xlsx",
            period_from=date(2026, 5, 1),
            period_to=date(2026, 5, 31),
            status='processed'
        )
        employee = Employee.objects.create(
            employee_no="EMP999",
            name="Cascade Test Employee"
        )
        summary = MonthlySummary.objects.create(
            upload=upload,
            employee=employee,
            month_year="May 2026"
        )
        record = AttendanceRecord.objects.create(
            upload=upload,
            employee=employee,
            date=date(2026, 5, 15),
            day_of_week="Fri",
            raw_punches=""
        )
        
        # Confirm they exist
        self.assertEqual(UploadedFile.objects.count(), 1)
        self.assertEqual(MonthlySummary.objects.count(), 1)
        self.assertEqual(AttendanceRecord.objects.count(), 1)
        
        # Delete upload
        upload.delete()
        
        # Confirm that MonthlySummary and AttendanceRecord were cascaded and deleted
        self.assertEqual(UploadedFile.objects.count(), 0)
        self.assertEqual(MonthlySummary.objects.count(), 0)
        self.assertEqual(AttendanceRecord.objects.count(), 0)
        # Employee should NOT be deleted (not cascading)
        self.assertEqual(Employee.objects.count(), 1)


class AIColumnMapperTestCase(TestCase):
    def test_jaro_winkler_similarity(self):
        from attendance.parser import AIColumnMapper
        # High similarity matches
        score1 = AIColumnMapper.jaro_winkler_similarity("empid", "emp id")
        score2 = AIColumnMapper.jaro_winkler_similarity("punchtime", "punch time")
        self.assertGreaterEqual(score1, 0.8)
        self.assertGreaterEqual(score2, 0.8)
        
        # Low similarity matches
        score3 = AIColumnMapper.jaro_winkler_similarity("salary", "employee id")
        self.assertLess(score3, 0.7)

    def test_compute_signature(self):
        from attendance.parser import AIColumnMapper
        df = pd.DataFrame([
            ["Emp ID#", "Emp-Name", "Punch_Time", "Log Date"]
        ])
        sig = AIColumnMapper.compute_signature(df, 0)
        # Expected sorted signature: "empid,empname,logdate,punchtime"
        self.assertEqual(sig, "empid,empname,logdate,punchtime")

    def test_self_learning_behavior(self):
        from attendance.parser import AIColumnMapper
        from attendance.models import ParserMemory

        # 1. Start with empty memory
        self.assertEqual(ParserMemory.objects.count(), 0)
        
        # 2. Mock tabular layout with unknown columns
        header_row = ["Employee ID Code", "Worker Full Name", "Clock In Time", "Calendar Date"]
        row1 = ["E101", "Charlie", "09:00", "2026-06-01"]
        df = pd.DataFrame([header_row, row1])
        
        # 3. Parse first time - will use AIColumnMapper and save to ParserMemory
        res = _parse_adaptive(df, 'xlsx', 'June_2026')
        
        self.assertEqual(len(res['employees']), 1)
        self.assertEqual(res['employees'][0]['name'], "Charlie")
        self.assertEqual(res['employees'][0]['employee_no'], "E101")
        
        # Should create a memory entry
        self.assertEqual(ParserMemory.objects.count(), 1)
        mem = ParserMemory.objects.first()
        self.assertEqual(mem.layout_type, 'tabular')
        self.assertIn("employeeidcode", mem.file_signature)
        self.assertIn("workerfullname", mem.file_signature)
        
        # 4. Parse a second time with same layout
        # This time, it will hit ParserMemory instead of fuzzy matching
        res2 = _parse_adaptive(df, 'xlsx', 'June_2026_re')
        self.assertEqual(len(res2['employees']), 1)
        self.assertEqual(res2['employees'][0]['name'], "Charlie")


class LeaveAndSessionFormattingTestCase(TestCase):
    def test_detect_leave(self):
        from attendance.parser import _detect_leave
        
        # Test full leave name variations (spaced or not)
        self.assertEqual(_detect_leave("unplanned leave"), "unplanned_leave")
        self.assertEqual(_detect_leave("planned leave"), "planned_leave")
        self.assertEqual(_detect_leave("sick leave"), "sick_leave")
        self.assertEqual(_detect_leave("half day leave"), "half_day")
        self.assertEqual(_detect_leave("half day"), "half_day")
        
        # Test abbreviations
        self.assertEqual(_detect_leave("upl"), "unplanned_leave")
        self.assertEqual(_detect_leave("pl"), "planned_leave")
        self.assertEqual(_detect_leave("sl"), "sick_leave")
        self.assertEqual(_detect_leave("hd"), "half_day")
        self.assertEqual(_detect_leave("hdl"), "half_day")
        
    def test_session_calculation_and_overnight(self):
        from attendance.parser import _calc_sessions
        
        # Test standard double punches
        calc = _calc_sessions(["09:18", "18:22"])
        self.assertEqual(len(calc['sessions']), 1)
        self.assertEqual(calc['sessions'][0]['in'], "09:18")
        self.assertEqual(calc['sessions'][0]['out'], "18:22")
        self.assertEqual(calc['is_overnight'], False)
        
        # Test multiple punches (4 punches)
        calc2 = _calc_sessions(["09:18", "12:00", "13:00", "18:22"])
        self.assertEqual(len(calc2['sessions']), 2)
        self.assertEqual(calc2['sessions'][0]['in'], "09:18")
        self.assertEqual(calc2['sessions'][0]['out'], "12:00")
        self.assertEqual(calc2['sessions'][1]['in'], "13:00")
        self.assertEqual(calc2['sessions'][1]['out'], "18:22")
        self.assertEqual(calc2['is_overnight'], False)

        # Test overnight shift (ends next day)
        calc3 = _calc_sessions(["22:00", "06:00"])
        self.assertEqual(len(calc3['sessions']), 1)
        self.assertEqual(calc3['sessions'][0]['in'], "22:00")
        self.assertEqual(calc3['sessions'][0]['out'], "06:00")
        self.assertEqual(calc3['sessions'][0]['duration_mins'], 8 * 60) # 8 hours
        self.assertEqual(calc3['is_overnight'], True)

    def test_views_formatting_saving(self):
        from attendance.models import Employee, UploadedFile, AttendanceRecord
        from datetime import date
        
        upload = UploadedFile.objects.create(
            file_name="test.xlsx",
            period_from=date(2026, 5, 1),
            period_to=date(2026, 5, 31),
            status="processed"
        )
        emp = Employee.objects.create(employee_no="TEST001", name="Test User")
        
        # Mock what parse_attendance_file returns inside emp_data['days'][day_num]
        day_data = {
            'day_of_week': 'Mon',
            'raw_punches': ['09:18', '10:03', '18:22'],
            'login': '09:18',
            'logout': None,
            'sessions': [{'in': '09:18', 'out': '10:03', 'duration_mins': 45}],
            'total_hours': 0.75,
            'billable_hours': 0.75,
            'break_deducted_mins': 0,
            'overtime_hours': 0,
            'status': 'missing_logout',
            'is_overnight': False
        }
        
        raw_punches_list = day_data.get('raw_punches', [])
        raw_punches_str = "\n".join(raw_punches_list)
        
        sessions = day_data.get('sessions', [])
        session_strs = []
        for s in sessions:
            dur = s.get('duration_mins', 0)
            h = dur // 60
            m = dur % 60
            session_strs.append(f"{s['in']} -> {s['out']} ({h}h{m}m)")
        
        if len(raw_punches_list) % 2 != 0 and len(raw_punches_list) > 0:
            session_strs.append(f"{raw_punches_list[-1]} -> ?")
            
        check_ins_outs_str = ", ".join(session_strs)
        
        rec = AttendanceRecord.objects.create(
            employee=emp,
            date=date(2026, 5, 11),
            upload=upload,
            day_of_week=day_data.get('day_of_week'),
            raw_punches=raw_punches_str,
            sessions_json=sessions,
            check_ins_outs=check_ins_outs_str,
            status=day_data.get('status'),
            is_overnight=day_data.get('is_overnight')
        )
        
        # Verify db record
        saved_rec = AttendanceRecord.objects.get(pk=rec.pk)
        self.assertEqual(saved_rec.raw_punches, "09:18\n10:03\n18:22")
        self.assertEqual(saved_rec.check_ins_outs, "09:18 -> 10:03 (0h45m), 18:22 -> ?")
        self.assertEqual(saved_rec.status, "missing_logout")


from unittest.mock import patch, MagicMock

class NewAttendanceFeaturesTestCase(TestCase):
    def test_p_a_ab_leave_detection(self):
        from attendance.parser import _detect_leave
        
        # Test detection of P, A, AB, Present, Absent
        self.assertEqual(_detect_leave("P"), "satisfied")
        self.assertEqual(_detect_leave("p"), "satisfied")
        self.assertEqual(_detect_leave("Present"), "satisfied")
        self.assertEqual(_detect_leave("present"), "satisfied")
        self.assertEqual(_detect_leave("A"), "absent")
        self.assertEqual(_detect_leave("a"), "absent")
        self.assertEqual(_detect_leave("AB"), "absent")
        self.assertEqual(_detect_leave("ab"), "absent")
        self.assertEqual(_detect_leave("Absent"), "absent")
        self.assertEqual(_detect_leave("absent"), "absent")
        
        # Short strings shouldn't trigger prefix matching (e.g. "admin", "page")
        self.assertIsNone(_detect_leave("admin"))
        self.assertIsNone(_detect_leave("page"))
        
    def test_day_record_present_override(self):
        from attendance.parser import _day_record
        from datetime import date
        
        # Present day ("satisfied") should have 8.0 hours and ["P"] punches
        rec_p = _day_record([], date(2026, 6, 1), leave_override='satisfied')
        self.assertEqual(rec_p['total_hours'], 8.0)
        self.assertEqual(rec_p['billable_hours'], 8.0)
        self.assertEqual(rec_p['raw_punches'], ["P"])
        self.assertEqual(rec_p['status'], 'satisfied')
        
        # Absent day should have 0.0 hours
        rec_a = _day_record([], date(2026, 6, 1), leave_override='absent')
        self.assertEqual(rec_a['total_hours'], 0.0)
        self.assertEqual(rec_a['billable_hours'], 0.0)
        self.assertEqual(rec_a['raw_punches'], [])
        self.assertEqual(rec_a['status'], 'absent')

    @patch('docx.Document')
    def test_load_docx_dataframe(self, mock_docx):
        from attendance.parser import _load_dataframe
        # Create mock tables/rows/cells structure
        mock_cell1 = MagicMock(text="EMP001")
        mock_cell2 = MagicMock(text="John")
        mock_cell3 = MagicMock(text="P")
        mock_row = MagicMock(cells=[mock_cell1, mock_cell2, mock_cell3])
        mock_table = MagicMock(rows=[mock_row])
        mock_docx.return_value.tables = [mock_table]
        
        df, file_type, _ = _load_dataframe("dummy.docx")
        self.assertEqual(file_type, 'docx')
        self.assertEqual(df.shape, (1, 3))
        self.assertEqual(df.iloc[0, 0], "EMP001")
        self.assertEqual(df.iloc[0, 1], "John")
        self.assertEqual(df.iloc[0, 2], "P")

