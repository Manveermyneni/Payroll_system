from django.db import models


class Employee(models.Model):
    """
    One row per employee discovered from the uploaded file.
    employee_no  → the 'No.' column  (e.g. 1, 2, 3 …)
    name         → the 'Name' column (e.g. ASHA, PAVANI …)
    """
    employee_no = models.CharField(max_length=20, unique=True)
    name        = models.CharField(max_length=100)
    created_at  = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'employee'
        ordering = ['employee_no']

    def __str__(self):
        return f"{self.employee_no} – {self.name}"


class UploadedFile(models.Model):
    """Tracks every XLS/CSV file that has been uploaded."""
    file_name   = models.CharField(max_length=255)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    period_from = models.DateField(null=True, blank=True)
    period_to   = models.DateField(null=True, blank=True)
    status      = models.CharField(
        max_length=20,
        choices=[('pending', 'Pending'), ('processed', 'Processed'), ('error', 'Error')],
        default='pending',
    )
    error_message = models.TextField(blank=True, null=True)

    class Meta:
        db_table = 'uploaded_file'
        ordering = ['-uploaded_at']

    def __str__(self):
        return f"{self.file_name} ({self.status})"


class AttendanceRecord(models.Model):
    """
    One row = one calendar date for one employee.
    Stores the raw punches string AND all computed fields.
    """
    STATUS_CHOICES = [
        ('satisfied',        'Satisfied'),
        ('unsatisfied',      'Unsatisfied'),
        ('missing_logout',   'Missing Logout'),
        ('absent',           'Absent'),
        ('planned_leave',    'Planned Leave'),
        ('sick_leave',       'Sick Leave'),
        ('unplanned_leave',  'Unplanned Leave'),
        ('holiday',          'Holiday / Weekend'),
        ('half_day',         'Half Day'),
        ('work_from_home',   'Work From Home'),
        ('official_duty',    'Official Duty'),
        ('compensatory_off', 'Compensatory Off'),
    ]

    employee       = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='records')
    upload         = models.ForeignKey(UploadedFile, on_delete=models.CASCADE, related_name='records')
    date           = models.DateField()
    day_of_week    = models.CharField(max_length=3)          # Mon, Tue …

    # Raw punches exactly as read from the file  e.g. "09:18\n10:03\n18:22"
    raw_punches = models.TextField(blank=True, null=True)

    # Parsed first-IN / last-OUT after smart pairing
    login_time     = models.TimeField(null=True, blank=True)
    logout_time    = models.TimeField(null=True, blank=True)

    # All individual paired sessions stored as JSON
    # e.g. [{"in":"09:18","out":"10:03","hours":0.75}, {"in":"10:03","out":"18:22","hours":8.32}]
    sessions_json  = models.JSONField(default=list)

    # Formatted check ins and check outs for display in PostgreSQL
    # e.g. "09:18 -> 10:03 (0h45m), 10:03 -> 18:22 (8h19m)"
    check_ins_outs = models.TextField(blank=True, null=True)

    total_hours         = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    billable_hours      = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    break_deducted_mins = models.IntegerField(default=0)
    overtime_hours      = models.DecimalField(max_digits=5, decimal_places=2, default=0)

    status         = models.CharField(max_length=20, choices=STATUS_CHOICES, default='absent')
    is_overnight   = models.BooleanField(default=False)

    class Meta:
        db_table      = 'attendance_record'
        unique_together = ('employee', 'date')
        ordering      = ['date', 'employee']

    def __str__(self):
        return f"{self.employee.name} | {self.date} | {self.status}"


class MonthlySummary(models.Model):
    """
    Aggregated monthly stats per employee per upload period.
    Salary credit decision lives here.
    """
    employee           = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='summaries')
    upload             = models.ForeignKey(UploadedFile, on_delete=models.CASCADE, related_name='summaries')
    month_year         = models.CharField(max_length=20)   # e.g. "March 2026"

    total_working_days = models.IntegerField(default=0)
    days_present       = models.IntegerField(default=0)
    days_absent        = models.IntegerField(default=0)
    days_satisfied     = models.IntegerField(default=0)    # completed billing hours
    days_unsatisfied   = models.IntegerField(default=0)    # present but short hours
    days_missing_logout= models.IntegerField(default=0)
    planned_leaves     = models.IntegerField(default=0)
    sick_leaves        = models.IntegerField(default=0)
    unplanned_leaves   = models.IntegerField(default=0)
    days_pl            = models.IntegerField(default=0)
    days_sl            = models.IntegerField(default=0)
    days_upl           = models.IntegerField(default=0)
    days_half_day      = models.IntegerField(default=0)
    days_holiday       = models.IntegerField(default=0)
    working_days       = models.IntegerField(default=0)

    total_hours        = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    total_billable_hrs = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    total_overtime_hrs = models.DecimalField(max_digits=7, decimal_places=2, default=0)

    # Salary
    gross_salary       = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    per_day_salary     = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    deductions         = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    net_salary         = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    salary_status      = models.CharField(
        max_length=20,
        choices=[('credited', 'Credited'), ('on_hold', 'On Hold'), ('partial', 'Partial')],
        default='on_hold',
    )

    class Meta:
        db_table        = 'monthly_summary'
        unique_together = ('employee', 'upload')
        ordering        = ['employee']

    def __str__(self):
        return f"{self.employee.name} | {self.month_year} | {self.salary_status}"


class ParserMemory(models.Model):
    file_signature   = models.TextField(unique=True)
    layout_type      = models.CharField(max_length=20, choices=[('matrix', 'Matrix'), ('tabular', 'Tabular')])
    header_row_index = models.IntegerField(default=0)
    column_mapping   = models.JSONField()
    created_at       = models.DateTimeField(auto_now_add=True)
    updated_at       = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'parser_memory'

    def __str__(self):
        return f"{self.layout_type} memory – {self.file_signature[:50]}..."