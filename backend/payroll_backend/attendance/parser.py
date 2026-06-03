"""
attendance/parser.py
────────────────────
Smart biometric punch-pairing engine.

Rules (matching your XLS format):
  • Columns: No. | Name | Day-1 … Day-31
  • Each cell may contain multiple times separated by newlines: "09:18\n10:03\n18:22"
  • Pairing: first punch = IN, second = OUT, third = IN, fourth = OUT …
  • Odd number of punches → last punch has no pair → Missing Logout
  • Single punch only    → Missing Logout
  • Empty cell           → Absent / Leave
  • Overnight shift      → OUT time < IN time (crosses midnight)
"""

"""
Enterprise Attendance Intelligence Parser
==========================================
Supports every known format coming from your biometric system:

FORMAT A – "Cleo Matrix" (XLS/XLSX)
  Row 1: 'List of Logs'
  Row 2: Duration header  e.g. 01/03/2026 ~ 31/03/2026
  Row 3: No. | Name | 1 | 2 | 3 … 31   (day numbers)
  Row 4: (blank) | (blank) | Su | Mo …  (day-of-week abbreviations)
  Data rows: employee_no | name | cell-with-newline-separated-punches …

FORMAT B – "Simple In/Out" (XLSX/CSV)
  Has columns: emp id/employee_id, punch in, punch out  (date optional)
  One row per employee per day  OR  one row per punch

FORMAT C – "Total Punches Report" (CSV)
  Columns: Employee ID | First Name | Department | Date | No. of Punch(s) | Time
  Time cell is comma-separated list of punches for that day.
  Multiple rows per employee (one per active day).  Missing days → absent/UPL.
"""

import re
import os
import subprocess
import tempfile
import hashlib
from datetime import datetime, date, timedelta
from typing import Dict, List, Optional, Tuple

import pandas as pd


# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────
REQUIRED_HOURS   = 8.0        # hours needed for "satisfied" day
OVERTIME_AFTER   = 9.0        # hours after which OT kicks in
BREAK_THRESHOLD  = 5.0        # if session > this many hours, deduct break
BREAK_MINUTES    = 30         # break deduction in minutes
HALF_DAY_MAX_HRS = 4.5        # max hours to count as half-day

LEAVE_TOKENS = {
    # Full names / phrases (matched without spaces)
    'unplannedleave':  'unplanned_leave',
    'plannedleave':    'planned_leave',
    'sickleave':       'sick_leave',
    'halfdayleave':    'half_day',
    'halfday':         'half_day',
    'casualleave':     'planned_leave',
    'earnedleave':     'planned_leave',
    'workfromhome':    'work_from_home',
    'officialduty':    'official_duty',
    'compensatoryoff': 'compensatory_off',

    # Abbreviations
    'pl':   'planned_leave',
    'sl':   'sick_leave',
    'cl':   'planned_leave',     # casual leave → planned
    'el':   'planned_leave',     # earned leave
    'hd':   'half_day',
    'hdl':  'half_day',
    'upl':  'unplanned_leave',
    'ul':   'unplanned_leave',
    'wfh':  'work_from_home',
    'h':    'holiday',
    'ph':   'holiday',
    'nh':   'holiday',
    'od':   'official_duty',
    'co':   'compensatory_off',

    # Present / Absent indicators
    'p':       'satisfied',
    'present': 'satisfied',
    'pr':      'satisfied',
    'a':       'absent',
    'ab':      'absent',
    'absent':  'absent',
}

DOW_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']


# ─────────────────────────────────────────────────────────────────────────────
# Utility helpers
# ─────────────────────────────────────────────────────────────────────────────

def _col_norm(name: str) -> str:
    """Lowercase, strip spaces/underscores/dots/parens for fuzzy column matching."""
    return re.sub(r'[\s_\-\.\(\)]+', '', str(name).lower().strip())


def _parse_time(val) -> Optional[str]:
    """Return 'HH:MM' string from various time representations, or None."""
    if val is None:
        return None
    if isinstance(val, str):
        val = val.strip()
        if not val or val in ('-', '—', 'N/A', 'n/a'):
            return None
        # Handle formats: 09:30, 9:30, 09:30:00, 930
        m = re.match(r'^(\d{1,2}):(\d{2})', val)
        if m:
            return f"{int(m.group(1)):02d}:{m.group(2)}"
        m = re.match(r'^(\d{3,4})$', val)
        if m:
            s = val.zfill(4)
            return f"{s[:2]}:{s[2:]}"
        return None
    import datetime as _dt
    if isinstance(val, _dt.time):
        return f"{val.hour:02d}:{val.minute:02d}"
    if isinstance(val, _dt.datetime):
        return f"{val.hour:02d}:{val.minute:02d}"
    # numeric: Excel time fraction
    if isinstance(val, float) and 0 <= val < 1:
        mins_total = round(val * 24 * 60)
        return f"{mins_total // 60:02d}:{mins_total % 60:02d}"
    return None


def _parse_date(val) -> Optional[date]:
    """Parse various date representations."""
    if val is None:
        return None
    if isinstance(val, (date, datetime)):
        return val if isinstance(val, date) else val.date()
    s = str(val).strip()
    for fmt in ('%d-%m-%Y', '%Y-%m-%d', '%d/%m/%Y', '%m/%d/%Y',
                '%d-%b-%Y', '%d %b %Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def _parse_duration_header(header_str: str) -> Tuple[Optional[date], Optional[date]]:
    """Parse '01/03/2026 ~ 31/03/2026' style headers."""
    if not header_str:
        return None, None
    parts = re.split(r'[~\-–—to]+', str(header_str))
    dates = []
    for p in parts:
        d = _parse_date(p.strip())
        if d:
            dates.append(d)
    if len(dates) >= 2:
        return min(dates), max(dates)
    if len(dates) == 1:
        return dates[0], dates[0]
    return None, None


def _punches_from_cell(cell_val) -> List[str]:
    """Extract list of 'HH:MM' punches from a cell that may contain
    newline-separated or comma-separated times."""
    if cell_val is None:
        return []
    s = str(cell_val).strip()
    if not s:
        return []
    # Split on newlines or commas
    raw = re.split(r'[\n,]+', s)
    result = []
    for tok in raw:
        t = _parse_time(tok.strip())
        if t:
            result.append(t)
    return result


def _detect_leave(cell_val) -> Optional[str]:
    """Detect if a cell contains a leave code."""
    if cell_val is None:
        return None
    s = str(cell_val).strip().lower()
    # Remove whitespace for token matching
    token = re.sub(r'\s+', '', s)
    for key, val in LEAVE_TOKENS.items():
        if token == key:
            return val
        # For single-character/short tokens like p, a, ab, h, require exact match only
        if key in ('p', 'a', 'ab', 'h') and token == key:
            return val
        if key not in ('p', 'a', 'ab', 'h') and token.startswith(key) and (len(token) == len(key) or not token[len(key)].isalpha()):
            return val
    return None


def _time_to_mins(t: str) -> int:
    """'HH:MM' → integer minutes since midnight."""
    h, m = t.split(':')
    return int(h) * 60 + int(m)


def _mins_to_hours(m: int) -> float:
    return round(m / 60, 4)


def _calc_sessions(punches: List[str]) -> dict:
    """
    Given a sorted list of punch times, calculate:
    - sessions: list of {in, out, duration_mins}
    - total_hours, billable_hours, break_deducted_mins, overtime_hours
    - login (first punch), logout (last punch if count even)
    - status hint
    """
    if not punches:
        return dict(sessions=[], total_hours=0, billable_hours=0,
                    break_deducted_mins=0, overtime_hours=0,
                    login=None, logout=None, status_hint='absent', is_overnight=False)

    # Remove consecutive duplicates while preserving order
    unique_punches = []
    for p in punches:
        if not unique_punches or p != unique_punches[-1]:
            unique_punches.append(p)

    # Check if the unique punches are already in a chronological sequence (allowing at most one midnight crossing)
    is_chronological = True
    drops = 0
    for i in range(len(unique_punches) - 1):
        t1 = _time_to_mins(unique_punches[i])
        t2 = _time_to_mins(unique_punches[i+1])
        if t2 <= t1:
            drops += 1
            if drops > 1:
                is_chronological = False
                break

    if is_chronological and len(unique_punches) > 0:
        punches = unique_punches
    else:
        punches = sorted(list(set(punches)), key=_time_to_mins)

    # If odd number, last punch has no pair → missing logout
    has_missing_logout = len(punches) % 2 != 0

    # Pair up: IN OUT IN OUT …
    sessions = []
    pairs = punches[:] if not has_missing_logout else punches[:]
    # Process pairs
    idx = 0
    is_overnight = False
    while idx + 1 < len(pairs):
        p_in  = pairs[idx]
        p_out = pairs[idx + 1]
        dur   = _time_to_mins(p_out) - _time_to_mins(p_in)
        if dur < 0:
            dur += 24 * 60  # overnight
            is_overnight = True
        sessions.append({'in': p_in, 'out': p_out, 'duration_mins': dur})
        idx += 2

    total_mins = sum(s['duration_mins'] for s in sessions)

    # Break deduction: for sessions > BREAK_THRESHOLD hours
    break_mins = 0
    for s in sessions:
        if s['duration_mins'] > BREAK_THRESHOLD * 60:
            break_mins += BREAK_MINUTES

    billable_mins = max(0, total_mins - break_mins)
    billable_hrs  = _mins_to_hours(billable_mins)
    total_hrs     = _mins_to_hours(total_mins)

    ot_hrs = max(0.0, round(billable_hrs - OVERTIME_AFTER, 4))

    if has_missing_logout and len(punches) == 1:
        sh = 'missing_logout'
    elif has_missing_logout:
        sh = 'missing_logout'
    elif billable_hrs >= REQUIRED_HOURS:
        sh = 'satisfied'
    elif billable_hrs > 0:
        sh = 'unsatisfied'
    else:
        sh = 'absent'

    return dict(
        sessions            = sessions,
        total_hours         = total_hrs,
        billable_hours      = billable_hrs,
        break_deducted_mins = break_mins,
        overtime_hours      = ot_hrs,
        login               = punches[0],
        logout              = punches[-1] if not has_missing_logout else None,
        status_hint         = sh,
        is_overnight        = is_overnight,
    )


def _day_record(punches: List[str], date_obj: date, leave_override=None) -> dict:
    """Build a complete day dict from raw punches (or leave override)."""
    dow = DOW_NAMES[date_obj.weekday()]

    if leave_override:
        is_satisfied = (leave_override == 'satisfied')
        return dict(
            date=str(date_obj), day_of_week=dow,
            raw_punches=["P"] if is_satisfied else [],
            login=None, logout=None,
            sessions=[],
            total_hours=8.0 if is_satisfied else 0,
            billable_hours=8.0 if is_satisfied else 0,
            break_deducted_mins=0, overtime_hours=0,
            status=leave_override,
            is_overnight=False,
        )

    calc = _calc_sessions(punches)
    status = calc['status_hint']

    # Weekend auto-label
    if date_obj.weekday() == 6 and not punches:   # Sunday
        status = 'holiday'
    elif date_obj.weekday() == 5 and not punches:  # Saturday
        status = 'holiday'

    return dict(
        date=str(date_obj), day_of_week=dow,
        raw_punches=punches,
        login=calc['login'],
        logout=calc['logout'],
        sessions=calc['sessions'],
        total_hours=calc['total_hours'],
        billable_hours=calc['billable_hours'],
        break_deducted_mins=calc['break_deducted_mins'],
        overtime_hours=calc['overtime_hours'],
        status=status,
        is_overnight=calc['is_overnight'],
    )


def _fill_missing_days(days_dict: Dict[int, dict], period_from: date, period_to: date) -> Dict[int, dict]:
    """Ensure every day in the month has an entry; missing days → unplanned_leave."""
    current = period_from
    while current <= period_to:
        d = current.day
        if d not in days_dict:
            dow = DOW_NAMES[current.weekday()]
            # Weekends become holiday if absent
            status = 'holiday' if current.weekday() >= 5 else 'unplanned_leave'
            days_dict[d] = dict(
                date=str(current), day_of_week=dow,
                raw_punches=[], login=None, logout=None,
                sessions=[], total_hours=0, billable_hours=0,
                break_deducted_mins=0, overtime_hours=0,
                status=status,
            )
        current += timedelta(days=1)
    return days_dict


# ─────────────────────────────────────────────────────────────────────────────
# FORMAT A – Cleo Matrix (XLS/XLSX with day-columns)
# ─────────────────────────────────────────────────────────────────────────────

def _parse_cleo_matrix(df: pd.DataFrame, sheet_name='') -> dict:
    """
    Expects raw dataframe loaded with header=None.
    Row 0: 'List of Logs' title
    Row 1: Duration header with date range
    Row 2: No. | Name | 1 | 2 … 31
    Row 3: day-of-week abbreviations
    Row 4+: employee rows
    """
    errors = []
    employees = []

    # ── Find period from row 1 ──
    period_from, period_to = None, None
    for cell in df.iloc[1]:
        if isinstance(cell, str) and '~' in cell:
            period_from, period_to = _parse_duration_header(cell)
            break

    if not period_from:
        # Try to infer from sheet name e.g. 'Mar-26'
        m = re.search(r'(\w+)[_\-](\d{2,4})', sheet_name)
        if m:
            try:
                mon = m.group(1)[:3].capitalize()
                yr  = m.group(2)
                if len(yr) == 2:
                    yr = '20' + yr
                period_from = datetime.strptime(f'01-{mon}-{yr}', '%d-%b-%Y').date()
                import calendar
                last_day = calendar.monthrange(period_from.year, period_from.month)[1]
                period_to = period_from.replace(day=last_day)
            except Exception:
                pass

    if not period_from:
        errors.append('Could not detect period from Cleo Matrix header.')
        return dict(employees=[], period_from=None, period_to=None, errors=errors)

    # ── Row 2 has day numbers starting at column index 2 ──
    day_row = df.iloc[2].tolist()
    # day_row[0] = 'No.', day_row[1] = 'Name', day_row[2..] = 1,2,…31

    # Build a mapping: column_index → date
    col_to_date: Dict[int, date] = {}
    for col_idx, val in enumerate(day_row):
        if col_idx < 2:
            continue
        try:
            day_num = int(float(str(val)))
        except (ValueError, TypeError):
            continue
        try:
            d = period_from.replace(day=day_num)
            col_to_date[col_idx] = d
        except ValueError:
            pass  # day 31 on a 30-day month

    # ── Data rows start at index 4 ──
    for row_idx in range(4, len(df)):
        row = df.iloc[row_idx].tolist()
        emp_no_raw = row[0]
        emp_name   = row[1]

        if not emp_name or str(emp_name).strip() in ('', 'None'):
            continue
        emp_name = str(emp_name).strip()

        # emp_no might be numeric — stringify
        emp_no = str(int(float(str(emp_no_raw)))) if emp_no_raw not in (None, '') else emp_name[:6].upper()

        days: Dict[int, dict] = {}

        for col_idx, day_date in col_to_date.items():
            if col_idx >= len(row):
                continue
            cell = row[col_idx]

            # Check leave code first
            leave = _detect_leave(cell)
            if leave:
                days[day_date.day] = _day_record([], day_date, leave_override=leave)
                continue

            punches = _punches_from_cell(cell)
            if punches or cell is not None:
                days[day_date.day] = _day_record(punches, day_date)

        days = _fill_missing_days(days, period_from, period_to)
        employees.append(dict(employee_no=emp_no, name=emp_name, days=days))

    return dict(employees=employees, period_from=period_from, period_to=period_to, errors=errors)


# ─────────────────────────────────────────────────────────────────────────────
# FORMAT B – Simple In/Out (XLSX/CSV: emp_id, punch_in, punch_out)
# ─────────────────────────────────────────────────────────────────────────────

def _parse_simple_inout(df: pd.DataFrame) -> dict:
    errors = []
    employees = []
    norm = {_col_norm(c): c for c in df.columns}

    # Map normalised names to actual column names
    def gc(*keys):
        for k in keys:
            if k in norm:
                return norm[k]
        return None

    emp_col  = gc('empid', 'employeeid', 'empno', 'employeeno', 'id', 'employeenumber')
    name_col = gc('name', 'employeename', 'empname', 'firstname', 'fullname')
    in_col   = gc('punchin', 'login', 'timein', 'intime', 'checkin', 'clockin')
    out_col  = gc('punchout', 'logout', 'timeout', 'outtime', 'checkout', 'clockout')
    date_col = gc('date', 'attendancedate', 'day')
    dept_col = gc('department', 'dept', 'cmpcode', 'companycode')
    status_col = gc('status', 'remarks', 'attendance', 'attendancestatus', 'leave', 'leavetype', 'state', 'remark')

    if not emp_col:
        errors.append("Could not find employee ID column in Simple In/Out file.")
        return dict(employees=[], period_from=None, period_to=None, errors=errors)

    # Determine period
    all_dates = []
    if date_col:
        for val in df[date_col].dropna():
            d = _parse_date(val)
            if d:
                all_dates.append(d)

    # If no date column, assume today's month
    if not all_dates:
        today = date.today()
        import calendar
        period_from = today.replace(day=1)
        period_to   = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    else:
        period_from = min(all_dates)
        period_to   = max(all_dates)
        # Extend to full month
        import calendar
        period_from = period_from.replace(day=1)
        period_to   = period_to.replace(day=calendar.monthrange(period_to.year, period_to.month)[1])

    # Group rows by employee
    emp_groups: Dict[str, dict] = {}

    for _, row in df.iterrows():
        eid = str(row[emp_col]).strip() if emp_col else 'UNK'
        ename = str(row[name_col]).strip() if name_col and name_col in df.columns else eid

        if eid in ('', 'nan', 'None'):
            continue

        if eid not in emp_groups:
            emp_groups[eid] = dict(name=ename, punch_map={})

        # Get date for this row
        if date_col:
            row_date = _parse_date(row[date_col])
        else:
            row_date = period_from  # single-day file

        if not row_date:
            continue

        pin  = _parse_time(row[in_col])  if in_col  else None
        pout = _parse_time(row[out_col]) if out_col else None

        # Check leave status in status/remarks/time fields
        row_status = row[status_col] if status_col and status_col in df.columns else None
        leave_code = _detect_leave(row_status) if row_status else None
        if not leave_code and in_col and in_col in df.columns:
            leave_code = _detect_leave(row[in_col])
        if not leave_code and out_col and out_col in df.columns:
            leave_code = _detect_leave(row[out_col])

        day_num = row_date.day
        if day_num not in emp_groups[eid]['punch_map']:
            emp_groups[eid]['punch_map'][day_num] = {'date': row_date, 'punches': [], 'leave_override': None}

        if pin:
            emp_groups[eid]['punch_map'][day_num]['punches'].append(pin)
        if pout:
            emp_groups[eid]['punch_map'][day_num]['punches'].append(pout)
        if leave_code:
            emp_groups[eid]['punch_map'][day_num]['leave_override'] = leave_code

    for eid, edata in emp_groups.items():
        days: Dict[int, dict] = {}
        for day_num, pdata in edata['punch_map'].items():
            days[day_num] = _day_record(pdata['punches'], pdata['date'], leave_override=pdata.get('leave_override'))
        days = _fill_missing_days(days, period_from, period_to)
        employees.append(dict(employee_no=eid, name=edata['name'], days=days))

    return dict(employees=employees, period_from=period_from, period_to=period_to, errors=errors)


# ─────────────────────────────────────────────────────────────────────────────
# FORMAT C – Total Punches Report (CSV)
# Cols: Employee ID | First Name | Department | Date | No. of Punch(s) | Time
# ─────────────────────────────────────────────────────────────────────────────

def _parse_total_punches(df: pd.DataFrame) -> dict:
    errors = []
    employees = []
    norm = {_col_norm(c): c for c in df.columns}

    def gc(*keys):
        for k in keys:
            if k in norm:
                return norm[k]
        return None

    emp_id_col  = gc('employeeid', 'empid', 'id', 'employeeno')
    name_col    = gc('firstname', 'name', 'employeename', 'empname')
    date_col    = gc('date', 'attendancedate')
    time_col    = gc('time', 'punchtimes', 'times', 'punchtime')
    status_col  = gc('status', 'remarks', 'attendance', 'attendancestatus', 'leave', 'leavetype', 'state', 'remark')

    if not emp_id_col or not date_col or not time_col:
        errors.append(f"Total Punches CSV missing required columns. Found: {list(df.columns)}")
        return dict(employees=[], period_from=None, period_to=None, errors=errors)

    all_dates = []
    for val in df[date_col].dropna():
        d = _parse_date(val)
        if d:
            all_dates.append(d)

    if not all_dates:
        errors.append("No valid dates found in Total Punches CSV.")
        return dict(employees=[], period_from=None, period_to=None, errors=errors)

    import calendar
    period_from = min(all_dates).replace(day=1)
    last        = max(all_dates)
    period_to   = last.replace(day=calendar.monthrange(last.year, last.month)[1])

    # Group by employee
    emp_groups: Dict[str, dict] = {}

    for _, row in df.iterrows():
        eid   = str(row[emp_id_col]).strip()
        ename = str(row[name_col]).strip() if name_col else eid
        if eid in ('', 'nan', 'None'):
            continue

        row_date = _parse_date(row[date_col])
        if not row_date:
            continue

        # Parse comma-separated times in Time column
        time_raw = str(row[time_col]) if pd.notna(row[time_col]) else ''
        punches = []
        for tok in re.split(r'[,;\s]+', time_raw):
            t = _parse_time(tok.strip())
            if t:
                punches.append(t)

        # Check leave status
        row_status = row[status_col] if status_col and status_col in df.columns else None
        leave_code = _detect_leave(row_status) if row_status else None
        if not leave_code and time_col and time_col in df.columns:
            leave_code = _detect_leave(row[time_col])

        if eid not in emp_groups:
            emp_groups[eid] = dict(name=ename, punch_map={})

        day_num = row_date.day
        if day_num not in emp_groups[eid]['punch_map']:
            emp_groups[eid]['punch_map'][day_num] = {'date': row_date, 'punches': [], 'leave_override': None}

        emp_groups[eid]['punch_map'][day_num]['punches'].extend(punches)
        if leave_code:
            emp_groups[eid]['punch_map'][day_num]['leave_override'] = leave_code

    for eid, edata in emp_groups.items():
        days: Dict[int, dict] = {}
        for day_num, pdata in edata['punch_map'].items():
            clean_punches = sorted(list(set(pdata['punches'])), key=_time_to_mins)
            days[day_num] = _day_record(clean_punches, pdata['date'], leave_override=pdata.get('leave_override'))
        days = _fill_missing_days(days, period_from, period_to)
        employees.append(dict(employee_no=eid, name=edata['name'], days=days))

    return dict(employees=employees, period_from=period_from, period_to=period_to, errors=errors)


# ─────────────────────────────────────────────────────────────────────────────
# Auto-detect & route to correct parser
# ─────────────────────────────────────────────────────────────────────────────

def _is_cleo_matrix(df: pd.DataFrame) -> bool:
    """Detect Cleo-style matrix by checking first cell of first row."""
    if df.empty or len(df) < 3:
        return False
    first_cell = str(df.iloc[0, 0]).lower().strip()
    if 'list of logs' in first_cell:
        return True
    # Check row 2 for day numbers 1-31 starting at col 2
    try:
        row2 = df.iloc[2].tolist()
        nums = [v for v in row2[2:] if isinstance(v, (int, float)) and 1 <= v <= 31]
        if len(nums) >= 20:
            return True
    except Exception:
        pass
    return False


def _is_total_punches(df: pd.DataFrame) -> bool:
    """Detect Total Punches CSV by checking column names."""
    norm_cols = {_col_norm(c) for c in df.columns}
    required = {'nofpunchs', 'noofpunchs', 'numberofpunches', 'numpunches',
                'noofpunch', 'nofpunch'}
    if norm_cols & required:
        return True
    # Check for 'time' column with comma values
    time_col = None
    for c in df.columns:
        if _col_norm(c) in ('time', 'punchtimes', 'times'):
            time_col = c
            break
    if time_col:
        sample = df[time_col].dropna().head(3).astype(str)
        for v in sample:
            if ',' in v or re.search(r'\d{1,2}:\d{2}.*\d{1,2}:\d{2}', v):
                return True
    return False


def _load_dataframe(file_path: str) -> Tuple[Optional[pd.DataFrame], str, str]:
    """
    Load any xls/xlsx/csv file into a DataFrame.
    Returns (df, file_type, sheet_name).
    For XLS, reads natively using xlrd first, falls back to LibreOffice.
    """
    ext = os.path.splitext(file_path)[1].lower()

    if ext == '.csv':
        for enc in ('utf-8', 'latin-1', 'cp1252'):
            try:
                df = pd.read_csv(file_path, encoding=enc, header=0, dtype=str)
                return df, 'csv', ''
            except Exception:
                pass
        raise ValueError("Could not read CSV file.")

    if ext in ('.xlsx', '.xlsm'):
        from openpyxl import load_workbook
        wb = load_workbook(file_path, read_only=True, data_only=True)
        # Try each sheet; prefer first non-empty
        for sname in wb.sheetnames:
            ws = wb[sname]
            rows = list(ws.iter_rows(values_only=True))
            if rows:
                df = pd.DataFrame(rows)
                if not df.empty:
                    return df, 'xlsx', sname
        raise ValueError("No data found in XLSX.")

    if ext == '.xls':
        # Try reading natively with xlrd first (bypassing Pandas' version check for xlrd >= 2.0.1)
        try:
            import xlrd
            wb = xlrd.open_workbook(file_path)
            sname = wb.sheet_names()[0] if wb.sheet_names() else ''
            sheet = wb.sheet_by_index(0)
            data = []
            for r in range(sheet.nrows):
                row_values = []
                for c in range(sheet.ncols):
                    cell_type = sheet.cell_type(r, c)
                    val = sheet.cell_value(r, c)
                    if cell_type == xlrd.XL_CELL_DATE:
                        try:
                            from datetime import datetime
                            dt = xlrd.xldate_as_datetime(val, wb.datemode)
                            if dt.time() == datetime.min.time():
                                row_values.append(dt.strftime('%Y-%m-%d'))
                            else:
                                row_values.append(dt.strftime('%Y-%m-%d %H:%M:%S'))
                        except Exception:
                            row_values.append(str(val) if val is not None else None)
                    elif cell_type == xlrd.XL_CELL_NUMBER:
                        try:
                            if val == int(val):
                                row_values.append(str(int(val)))
                            else:
                                row_values.append(str(val))
                        except Exception:
                            row_values.append(str(val) if val is not None else None)
                    elif val is None or val == '':
                        row_values.append(None)
                    else:
                        row_values.append(str(val))
                data.append(row_values)
            df = pd.DataFrame(data)
            return df, 'xls', sname
        except Exception as e:
            # Fall back to LibreOffice conversion if xlrd fails
            tmp_dir = tempfile.mkdtemp()
            try:
                result = subprocess.run(
                    ['libreoffice', '--headless', '--convert-to', 'xlsx',
                     '--outdir', tmp_dir, file_path],
                    capture_output=True, text=True, timeout=60
                )
                base = os.path.splitext(os.path.basename(file_path))[0]
                converted = os.path.join(tmp_dir, base + '.xlsx')
                if os.path.exists(converted):
                    df, ftype, sname = _load_dataframe(converted)
                    return df, 'xls', sname
                raise ValueError(f"LibreOffice conversion failed: {result.stderr}")
            except Exception as sub_e:
                raise ValueError(f"Failed to parse XLS file. Tried native xlrd (error: {e}) and LibreOffice fallback (error: {sub_e})")

    if ext == '.docx':
        import docx
        doc = docx.Document(file_path)
        for table in doc.tables:
            data = []
            for row in table.rows:
                row_data = [cell.text.strip() for cell in row.cells]
                data.append(row_data)
            if data:
                df = pd.DataFrame(data)
                df = df.dropna(how='all')
                df = df.dropna(how='all', axis=1)
                if not df.empty:
                    return df, 'docx', ''
        raise ValueError("No table found in DOCX file.")

    if ext == '.pdf':
        try:
            import pdfplumber
            with pdfplumber.open(file_path) as pdf:
                for page in pdf.pages:
                    table = page.extract_table()
                    if table:
                        df = pd.DataFrame(table)
                        df = df.dropna(how='all')
                        df = df.dropna(how='all', axis=1)
                        if not df.empty:
                            return df, 'pdf', ''
            raise ValueError("No table found in PDF via pdfplumber.")
        except Exception as e:
            try:
                from pypdf import PdfReader
                reader = PdfReader(file_path)
                lines = []
                for page in reader.pages:
                    text = page.extract_text(extraction_mode="layout")
                    if text:
                        for line in text.split('\n'):
                            if line.strip():
                                parts = re.split(r'\s{2,}', line.strip())
                                if len(parts) >= 2:
                                    lines.append(parts)
                if lines:
                    df = pd.DataFrame(lines)
                    df = df.dropna(how='all')
                    df = df.dropna(how='all', axis=1)
                    return df, 'pdf', ''
                raise ValueError("Could not extract layout lines from PDF.")
            except Exception as e2:
                raise ValueError(f"Failed to parse PDF file. (pdfplumber: {e}, pypdf: {e2})")

    raise ValueError(f"Unsupported file type: {ext}")


def _parse_adaptive(df: pd.DataFrame, file_type: str, sheet_name: str) -> dict:
    """
    Highly robust adaptive parser that detects grid/matrix layouts or row-based
    layouts with arbitrary headers.
    """
    errors = []
    employees = []
    period_from = None
    period_to = None

    # 1. Search for month/year or date range in the top 10 rows
    for i in range(min(10, len(df))):
        for cell in df.iloc[i]:
            if pd.isna(cell):
                continue
            s = str(cell).strip()
            # Check for range: e.g. "01/03/2026 ~ 31/03/2026"
            if '~' in s or ' to ' in s.lower() or '-' in s:
                p_from, p_to = _parse_duration_header(s)
                if p_from and p_to:
                    period_from, period_to = p_from, p_to
                    break
        if period_from:
            break

    # Try to parse period from sheet name if not found
    if not period_from and sheet_name:
        m = re.search(r'(\w+)[_\-](\d{2,4})', sheet_name)
        if m:
            try:
                mon = m.group(1)[:3].capitalize()
                yr  = m.group(2)
                if len(yr) == 2:
                    yr = '20' + yr
                period_from = datetime.strptime(f'01-{mon}-{yr}', '%d-%b-%Y').date()
                import calendar
                last_day = calendar.monthrange(period_from.year, period_from.month)[1]
                period_to = period_from.replace(day=last_day)
            except Exception:
                pass

    # 2. Check for Grid/Matrix layout (days as columns, employees as rows)
    matrix_header_idx = -1
    day_cols = []
    
    for idx in range(min(10, len(df))):
        row = df.iloc[idx].tolist()
        nums = []
        for c_idx, val in enumerate(row):
            if pd.isna(val):
                continue
            try:
                d_val = int(float(str(val)))
                if 1 <= d_val <= 31:
                    nums.append((c_idx, d_val))
            except (ValueError, TypeError):
                # Check if it looks like a date
                parsed_d = _parse_date(val)
                if parsed_d:
                    nums.append((c_idx, parsed_d.day))
        
        if len(nums) >= 15:
            matrix_header_idx = idx
            day_cols = nums
            break

    if matrix_header_idx >= 0:
        if not period_from:
            full_dates = [df.iloc[matrix_header_idx, col_idx] for col_idx, _ in day_cols]
            date_samples = [_parse_date(d) for d in full_dates if d is not None]
            date_samples = [d for d in date_samples if d is not None]
            if date_samples:
                period_from = min(date_samples).replace(day=1)
                import calendar
                last_day = calendar.monthrange(period_from.year, period_from.month)[1]
                period_to = period_from.replace(day=last_day)
            else:
                today = date.today()
                import calendar
                period_from = today.replace(day=1)
                period_to = today.replace(day=calendar.monthrange(today.year, today.month)[1])

        # Find Employee ID and Name columns
        first_day_col = min(col_idx for col_idx, _ in day_cols)

        from .models import ParserMemory
        sig = AIColumnMapper.compute_signature(df, matrix_header_idx)
        memory = ParserMemory.objects.filter(file_signature=sig, layout_type='matrix').first()

        if memory:
            id_col_idx = memory.column_mapping.get('id_col', 0)
            name_col_idx = memory.column_mapping.get('name_col', 1 if first_day_col > 1 else 0)
        else:
            id_col_idx = 0
            name_col_idx = 1 if first_day_col > 1 else 0

            for col_idx in range(first_day_col):
                for row_idx in range(matrix_header_idx + 1):
                    cell_val = str(df.iloc[row_idx, col_idx]).lower().strip()
                    if any(k in cell_val for k in ('no', 'id', 'code', 'enroll', 'card', 'badge')):
                        id_col_idx = col_idx
                    elif any(k in cell_val for k in ('name', 'employee', 'fullname')):
                        name_col_idx = col_idx

            if sig:
                ParserMemory.objects.get_or_create(
                    file_signature=sig,
                    defaults={
                        'layout_type': 'matrix',
                        'header_row_index': matrix_header_idx,
                        'column_mapping': {'id_col': id_col_idx, 'name_col': name_col_idx}
                    }
                )

        for row_idx in range(matrix_header_idx + 1, len(df)):
            row = df.iloc[row_idx].tolist()
            if row_idx >= len(df):
                continue
            
            emp_name_val = row[name_col_idx] if name_col_idx < len(row) else None
            emp_id_val = row[id_col_idx] if id_col_idx < len(row) else None

            if pd.isna(emp_name_val) or str(emp_name_val).strip() in ('', 'None', 'nan'):
                continue
            
            emp_name = str(emp_name_val).strip()
            emp_id = str(emp_id_val).strip() if not pd.isna(emp_id_val) else emp_name[:6].upper()
            if emp_id.endswith('.0'):
                emp_id = emp_id[:-2]

            days_dict = {}
            for col_idx, d_num in day_cols:
                if col_idx >= len(row):
                    continue
                cell_val = row[col_idx]
                if pd.isna(cell_val):
                    continue
                
                try:
                    d_date = period_from.replace(day=d_num)
                except ValueError:
                    continue

                leave = _detect_leave(cell_val)
                if leave:
                    days_dict[d_date.day] = _day_record([], d_date, leave_override=leave)
                else:
                    punches = _punches_from_cell(cell_val)
                    if punches or cell_val is not None:
                        days_dict[d_date.day] = _day_record(punches, d_date)

            days_dict = _fill_missing_days(days_dict, period_from, period_to)
            employees.append(dict(employee_no=emp_id, name=emp_name, days=days_dict))

        return dict(employees=employees, period_from=period_from, period_to=period_to, errors=errors)

    # 3. Tabular List / Row-based Layout
    synonyms = {
        'id': ['empid', 'employeeid', 'id', 'empno', 'employeeno', 'code', 'enroll', 'card', 'badge', 'userid', 'user', 'no', 'number'],
        'name': ['name', 'employeename', 'empname', 'fullname', 'firstname', 'lastname', 'employee', 'username'],
        'date': ['date', 'day', 'attendancedate', 'logdate', 'workdate', 'punchdate', 'datetime', 'time'],
        'time': ['punchin', 'login', 'timein', 'intime', 'checkin', 'clockin', 'punchout', 'logout', 'timeout', 'outtime', 'checkout', 'clockout', 'time', 'punchtimes', 'times', 'punchtime', 'logs', 'punches', 'logtimes'],
        'status': ['status', 'remarks', 'attendance', 'attendancestatus', 'leave', 'leavetype', 'state', 'remark']
    }

    best_header_idx = -1
    column_mapping = {}

    from .models import ParserMemory

    # Check first 10 rows for any known signature in ParserMemory
    for r_idx in range(min(10, len(df))):
        sig = AIColumnMapper.compute_signature(df, r_idx)
        if sig:
            memory = ParserMemory.objects.filter(file_signature=sig, layout_type='tabular').first()
            if memory:
                best_header_idx = r_idx
                column_mapping = memory.column_mapping
                break

    if best_header_idx == -1:
        best_score = -1
        for r_idx in range(min(10, len(df))):
            mapping = AIColumnMapper.map_columns(df, r_idx, synonyms)
            current_score = len(mapping)
            if current_score > best_score and 'id' in mapping:
                best_score = current_score
                best_header_idx = r_idx
                column_mapping = mapping

        if best_header_idx == -1 or len(column_mapping) < 2:
            column_mapping = {'id': 0, 'name': 1}
            for c_idx in range(2, df.shape[1]):
                col_vals = df.iloc[:, c_idx].dropna().head(5).tolist()
                if any(_parse_date(v) for v in col_vals):
                    column_mapping['date'] = c_idx
                elif any(_parse_time(v) for v in col_vals):
                    column_mapping['time'] = c_idx
            
            if 'date' not in column_mapping:
                column_mapping['date'] = min(2, df.shape[1] - 1)
            if 'time' not in column_mapping and df.shape[1] > 3:
                column_mapping['time'] = min(3, df.shape[1] - 1)
            best_header_idx = 0
            
        # Save newly discovered signature
        sig = AIColumnMapper.compute_signature(df, best_header_idx)
        if sig:
            ParserMemory.objects.get_or_create(
                file_signature=sig,
                defaults={
                    'layout_type': 'tabular',
                    'header_row_index': best_header_idx,
                    'column_mapping': column_mapping
                }
            )

    df.columns = df.iloc[best_header_idx].tolist()
        
    data_start = best_header_idx + 1
    all_dates = []
    date_col = column_mapping.get('date')
    
    if date_col is not None:
        for idx in range(data_start, len(df)):
            if idx >= len(df):
                continue
            val = df.iloc[idx, date_col]
            d = _parse_date(val)
            if d:
                all_dates.append(d)

    if all_dates:
        period_from = min(all_dates).replace(day=1)
        import calendar
        last_d = max(all_dates)
        period_to = last_d.replace(day=calendar.monthrange(last_d.year, last_d.month)[1])
    else:
        today = date.today()
        import calendar
        period_from = today.replace(day=1)
        period_to = today.replace(day=calendar.monthrange(today.year, today.month)[1])

    emp_groups = {}
    id_col = column_mapping.get('id')
    name_col = column_mapping.get('name')
    
    time_cols = []
    for k, idx in column_mapping.items():
        if k == 'time':
            time_cols.append(idx)
    for c_idx in range(df.shape[1]):
        col_name = str(df.iloc[best_header_idx, c_idx]).lower().strip()
        if c_idx not in time_cols and any(w in col_name for w in ('checkin', 'checkout', 'clockin', 'clockout', 'punchin', 'punchout', 'login', 'logout', 'timein', 'timeout')):
            time_cols.append(c_idx)

    for idx in range(data_start, len(df)):
        if idx >= len(df):
            continue
        row = df.iloc[idx].tolist()
        
        emp_id_val = row[id_col] if id_col < len(row) else None
        if pd.isna(emp_id_val) or str(emp_id_val).strip() in ('', 'None', 'nan'):
            continue
            
        emp_id = str(emp_id_val).strip()
        if emp_id.endswith('.0'):
            emp_id = emp_id[:-2]
            
        emp_name = str(row[name_col]).strip() if (name_col is not None and name_col < len(row) and not pd.isna(row[name_col])) else emp_id

        row_date = None
        if date_col is not None and date_col < len(row):
            row_date = _parse_date(row[date_col])
        if not row_date:
            row_date = period_from

        # Check leave status
        row_status = None
        status_col = column_mapping.get('status')
        if status_col is not None and status_col < len(row):
            row_status = row[status_col]

        leave_code = _detect_leave(row_status) if row_status is not None and not pd.isna(row_status) else None
        if not leave_code:
            for t_col in time_cols:
                if t_col < len(row):
                    cell_val = row[t_col]
                    if not pd.isna(cell_val):
                        leave_code = _detect_leave(cell_val)
                        if leave_code:
                            break

        punches = []
        for t_col in time_cols:
            if t_col < len(row):
                cell_val = row[t_col]
                if not pd.isna(cell_val):
                    cell_str = str(cell_val)
                    if ',' in cell_str or '\n' in cell_str:
                        punches.extend(_punches_from_cell(cell_val))
                    else:
                        t = _parse_time(cell_val)
                        if t:
                            punches.append(t)

        if emp_id not in emp_groups:
            emp_groups[emp_id] = {'name': emp_name, 'punch_map': {}}

        day_num = row_date.day
        if day_num not in emp_groups[emp_id]['punch_map']:
            emp_groups[emp_id]['punch_map'][day_num] = {'date': row_date, 'punches': [], 'leave_override': None}
            
        emp_groups[emp_id]['punch_map'][day_num]['punches'].extend(punches)
        if leave_code:
            emp_groups[emp_id]['punch_map'][day_num]['leave_override'] = leave_code

    for emp_id, edata in emp_groups.items():
        days_dict = {}
        for day_num, pdata in edata['punch_map'].items():
            clean_punches = sorted(list(set(pdata['punches'])), key=_time_to_mins)
            days_dict[day_num] = _day_record(clean_punches, pdata['date'], leave_override=pdata.get('leave_override'))
        
        days_dict = _fill_missing_days(days_dict, period_from, period_to)
        employees.append(dict(employee_no=emp_id, name=edata['name'], days=days_dict))

    return dict(employees=employees, period_from=period_from, period_to=period_to, errors=errors)


def parse_attendance_file(file_path: str) -> dict:
    """
    Main entry point.  Returns:
    {
      employees: [ {employee_no, name, days: {1: {...}, 2: {...}, ...}} ],
      period_from: date | None,
      period_to:   date | None,
      format:      str,
      errors:      [str],
    }
    """
    df, file_type, sheet_name = _load_dataframe(file_path)

    # ── Format detection ──
    if _is_cleo_matrix(df):
        result = _parse_cleo_matrix(df, sheet_name)
        if result.get('employees'):
            result['format'] = 'cleo_matrix'
            return result

        # If multi-sheet xlsx, try all sheets
        if file_type in ('xlsx', 'xls'):
            from openpyxl import load_workbook
            wb = load_workbook(file_path, read_only=True, data_only=True)
            for sname in wb.sheetnames:
                ws = wb[sname]
                rows = list(ws.iter_rows(values_only=True))
                if rows:
                    sheet_df = pd.DataFrame(rows)
                    if _is_cleo_matrix(sheet_df):
                        r2 = _parse_cleo_matrix(sheet_df, sname)
                        if r2['employees']:
                            result = r2
                            result['format'] = 'cleo_matrix'
                            return result

    # Standard row-based formats (work with a copy of df to preserve original structural info)
    df_copy = df.copy()

    # Apply header assignment logic for standard headers check
    header_row = 0
    for i in range(min(5, len(df_copy))):
        row = df_copy.iloc[i].tolist()
        str_count = sum(1 for v in row if isinstance(v, str) and v.strip())
        if str_count >= 2:
            header_row = i
            break
    df_copy.columns = df_copy.iloc[header_row].tolist()
    df_copy = df_copy.iloc[header_row + 1:].reset_index(drop=True)

    if _is_total_punches(df_copy):
        result = _parse_total_punches(df_copy)
        if result.get('employees'):
            result['format'] = 'total_punches_csv'
            return result

    result = _parse_simple_inout(df_copy)
    if result.get('employees'):
        result['format'] = 'simple_inout'
        return result

    # ── Adaptive Parser Fallback ──
    try:
        adaptive_result = _parse_adaptive(df, file_type, sheet_name)
        if adaptive_result.get('employees'):
            adaptive_result['format'] = 'adaptive_smart'
            return adaptive_result
    except Exception as e:
        # Append error but return default result
        result['errors'].append(f"Adaptive parser fallback error: {str(e)}")

    # Default fallback
    result['format'] = 'simple_inout_failed'
    return result


# ─────────────────────────────────────────────────────────────────────────────
# Monthly Summary Calculator
# ─────────────────────────────────────────────────────────────────────────────

def compute_monthly_summary(days: Dict[int, dict], gross_salary: float = 0) -> dict:
    """Compute MonthlySummary fields from a days dict."""
    days_present       = 0
    days_satisfied     = 0
    days_unsatisfied   = 0
    days_absent        = 0
    days_missing_logout= 0
    days_pl            = 0
    days_sl            = 0
    days_upl           = 0
    days_holiday       = 0
    days_half          = 0
    total_billable     = 0.0
    total_overtime     = 0.0

    for day_data in days.values():
        st = day_data.get('status', 'absent')
        bh = float(day_data.get('billable_hours', 0))
        oh = float(day_data.get('overtime_hours', 0))
        total_billable += bh
        total_overtime += oh

        if st == 'satisfied':
            days_present    += 1
            days_satisfied  += 1
        elif st == 'unsatisfied':
            days_present     += 1
            days_unsatisfied += 1
        elif st == 'missing_logout':
            days_present       += 1
            days_missing_logout += 1
        elif st == 'planned_leave':
            days_pl += 1
        elif st == 'sick_leave':
            days_sl += 1
        elif st == 'unplanned_leave':
            days_upl += 1
        elif st == 'holiday':
            days_holiday += 1
        elif st == 'half_day':
            days_half    += 1
            days_present += 1
        # absent counts neither present nor leave

    # Working days = all days minus holidays
    total_days   = len(days)
    working_days = total_days - days_holiday

    # Salary computation
    net_salary    = 0.0
    salary_status = 'on_hold'
    if gross_salary > 0 and working_days > 0:
        # Count leaves according to policy:
        # PL = paid, SL = paid (up to policy limit), UPL = unpaid
        effective_days = days_present + days_pl + days_sl + (days_half * 0.5)
        per_day_salary = gross_salary / working_days
        net_salary     = round(per_day_salary * effective_days, 2)
        ot_rate        = per_day_salary / 8  # per hour OT rate
        ot_pay         = round(total_overtime * ot_rate * 1.5, 2)
        net_salary     = min(net_salary + ot_pay, gross_salary * 1.5)  # cap at 1.5x

        if days_present + days_pl + days_sl == 0:
            salary_status = 'absent'
        elif net_salary >= gross_salary * 0.95:
            salary_status = 'credited'
        elif net_salary >= gross_salary * 0.7:
            salary_status = 'partial'
        else:
            salary_status = 'on_hold'

    return dict(
        days_present        = days_present,
        days_satisfied      = days_satisfied,
        days_unsatisfied    = days_unsatisfied,
        days_absent         = days_absent,
        days_missing_logout = days_missing_logout,
        days_pl             = days_pl,
        days_sl             = days_sl,
        days_upl            = days_upl,
        days_holiday        = days_holiday,
        days_half_day       = days_half,
        total_billable_hrs  = round(total_billable, 2),
        total_overtime_hrs  = round(total_overtime, 2),
        working_days        = working_days,
        net_salary          = net_salary,
        salary_status       = salary_status,
    )


class AIColumnMapper:
    """
    Fuzzy string matching engine using pure Python Jaro-Winkler similarity.
    Provides semantic column matching and signature generation for the learning parser.
    """

    @staticmethod
    def levenshtein_distance(s1: str, s2: str) -> int:
        if len(s1) < len(s2):
            return AIColumnMapper.levenshtein_distance(s2, s1)
        if len(s2) == 0:
            return len(s1)
        
        previous_row = range(len(s2) + 1)
        for i, c1 in enumerate(s1):
            current_row = [i + 1]
            for j, c2 in enumerate(s2):
                insertions = previous_row[j + 1] + 1
                deletions = current_row[j] + 1
                substitutions = previous_row[j] + (c1 != c2)
                current_row.append(min(insertions, deletions, substitutions))
            previous_row = current_row
            
        return previous_row[-1]

    @staticmethod
    def jaro_winkler_similarity(s1: str, s2: str) -> float:
        s1 = s1.lower().strip()
        s2 = s2.lower().strip()
        if s1 == s2:
            return 1.0
            
        len1 = len(s1)
        len2 = len(s2)
        if len1 == 0 or len2 == 0:
            return 0.0
            
        match_bound = max(len1, len2) // 2 - 1
        if match_bound < 0:
            match_bound = 0
            
        s1_matches = [False] * len1
        s2_matches = [False] * len2
        
        matches = 0
        transpositions = 0
        
        for i in range(len1):
            start = max(0, i - match_bound)
            end = min(len2, i + match_bound + 1)
            for j in range(start, end):
                if not s2_matches[j] and s1[i] == s2[j]:
                    s1_matches[i] = True
                    s2_matches[j] = True
                    matches += 1
                    break
                    
        if matches == 0:
            return 0.0
            
        k = 0
        for i in range(len1):
            if s1_matches[i]:
                while not s2_matches[k]:
                    k += 1
                if s1[i] != s2[k]:
                    transpositions += 1
                k += 1
                
        transpositions //= 2
        
        jaro = (matches / len1 + matches / len2 + (matches - transpositions) / matches) / 3.0
        
        prefix_len = 0
        max_prefix = min(4, min(len1, len2))
        for i in range(max_prefix):
            if s1[i] == s2[i]:
                prefix_len += 1
            else:
                break
                
        return jaro + prefix_len * 0.1 * (1.0 - jaro)

    @staticmethod
    def compute_signature(df: pd.DataFrame, header_row_idx: int) -> str:
        """
        Generate a unique, sorted string signature representing the columns in a sheet.
        """
        if header_row_idx < 0 or header_row_idx >= len(df):
            return ""
        row = df.iloc[header_row_idx].tolist()
        cleaned_headers = []
        for val in row:
            if pd.isna(val) or val is None:
                continue
            cleaned = re.sub(r'[^a-zA-Z0-9]', '', str(val).lower()).strip()
            if cleaned:
                cleaned_headers.append(cleaned)
        cleaned_headers.sort()
        return ",".join(cleaned_headers)

    @staticmethod
    def map_columns(df: pd.DataFrame, header_row_idx: int, synonyms: dict) -> dict:
        """
        Scans all columns in header row and returns mapped indices for each field.
        Uses Jaro-Winkler fuzzy matching.
        """
        if header_row_idx < 0 or header_row_idx >= len(df):
            return {}

        mapping = {}
        row = [str(val).lower().strip() for val in df.iloc[header_row_idx].tolist()]
        best_scores = {}

        for c_idx, val in enumerate(row):
            if pd.isna(val) or not val or val == 'nan':
                continue
            
            val_norm = re.sub(r'[^a-zA-Z0-9]', '', val).strip()
            best_key = None
            best_score = 0.0

            for key, words in synonyms.items():
                for word in words:
                    word_norm = re.sub(r'[^a-zA-Z0-9]', '', word).strip()
                    if word_norm == val_norm:
                        score = 1.0
                    elif word_norm in val_norm or val_norm in word_norm:
                        # Prioritize substring matches that are closer in length
                        len_ratio = min(len(word_norm), len(val_norm)) / max(len(word_norm), len(val_norm))
                        score = 0.8 + 0.15 * len_ratio
                    else:
                        score = AIColumnMapper.jaro_winkler_similarity(val_norm, word_norm)
                    
                    if score > best_score:
                        best_score = score
                        best_key = key

            if best_key and best_score >= 0.8:
                if best_key not in mapping or best_score > best_scores[best_key]:
                    mapping[best_key] = c_idx
                    best_scores[best_key] = best_score
                    
        return mapping