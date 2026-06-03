import React, { useState, useRef, useEffect, useCallback } from 'react';
import axios from 'axios';
import './App.css';

const API = window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1'
  ? `http://${window.location.hostname}:8000/api`
  : 'http://127.0.0.1:8000/api';

// ─── Status metadata ────────────────────────────────────────────────────────
const STATUS_META = {
  satisfied:       { label: 'Satisfied',        color: '#10b981', bg: '#052e16' },
  unsatisfied:     { label: 'Unsatisfied',      color: '#f59e0b', bg: '#2d1b00' },
  missing_logout:  { label: 'Miss. Logout',     color: '#8b5cf6', bg: '#1e0a3c' },
  absent:          { label: 'Absent',            color: '#ef4444', bg: '#300'    },
  planned_leave:   { label: 'Planned Leave',    color: '#3b82f6', bg: '#0c1a3c' },
  sick_leave:      { label: 'Sick Leave',       color: '#06b6d4', bg: '#042f2e' },
  unplanned_leave: { label: 'Unplanned Leave',  color: '#f97316', bg: '#2c1000' },
  holiday:         { label: 'Holiday',           color: '#64748b', bg: '#1e293b' },
  half_day:        { label: 'Half Day',          color: '#a855f7', bg: '#2e1065' },
  work_from_home:  { label: 'Work From Home',   color: '#0ea5e9', bg: '#082f49' },
  official_duty:   { label: 'Official Duty',    color: '#84cc16', bg: '#1a2e05' },
  credited:        { label: 'Credited',          color: '#10b981', bg: '#052e16' },
  on_hold:         { label: 'On Hold',           color: '#ef4444', bg: '#300'    },
  partial:         { label: 'Partial',           color: '#f59e0b', bg: '#2d1b00' },
};

function Badge({ status }) {
  const m = STATUS_META[status] || { label: status, color: '#64748b', bg: '#1e293b' };
  return (
    <span style={{
      background: m.bg, color: m.color,
      border: `1px solid ${m.color}44`,
      borderRadius: 4, padding: '2px 8px',
      fontSize: 11, fontFamily: 'var(--font-mono)', fontWeight: 500,
      whiteSpace: 'nowrap',
    }}>
      {m.label}
    </span>
  );
}

// ─── Upload Panel ────────────────────────────────────────────────────────────
function UploadPanel({ onResult, uploads, onSelectHistory, onDeleteHistory }) {
  const [file, setFile]         = useState(null);
  const [salary, setSalary]     = useState('');
  const [loading, setLoading]   = useState(false);
  const [error, setError]       = useState('');
  const [dragging, setDragging] = useState(false);
  const inputRef                = useRef();

  const handleFile = (f) => { setError(''); setFile(f); };

  const handleDrop = (e) => {
    e.preventDefault(); setDragging(false);
    const f = e.dataTransfer.files[0];
    if (f) handleFile(f);
  };

  const handleUpload = async () => {
    if (!file) { setError('Please select a file first.'); return; }
    setLoading(true); setError('');
    const form = new FormData();
    form.append('file', file);
    if (salary) form.append('gross_salary', salary);
    try {
      const res = await axios.post(`${API}/upload/`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      onResult(res.data);
    } catch (err) {
      setError(err.response?.data?.error || 'Upload failed. Is the Django server running?');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="upload-panel">
      <div className="upload-hero">
        <div className="hero-badge">PAYROLL AI</div>
        <h1>Biometric Attendance<br /><span className="accent">Intelligence</span></h1>
        <p className="hero-sub">
          Upload any biometric export or register — DOCX, PDF, Excel, or CSV files.<br />
          AI parses every structure, calculates billable hours &amp; credits salary.
        </p>
      </div>

      <div className="upload-card">
        <div
          className={`drop-zone ${dragging ? 'drag-over' : ''} ${file ? 'has-file' : ''}`}
          onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={handleDrop}
          onClick={() => inputRef.current.click()}
        >
          <input
            ref={inputRef} type="file" accept=".xls,.xlsx,.csv,.docx,.pdf"
            style={{ display: 'none' }}
            onChange={(e) => handleFile(e.target.files[0])}
          />
          {file ? (
            <div className="file-selected">
              <span className="file-icon">📄</span>
              <span className="file-name">{file.name}</span>
              <span className="file-size">{(file.size / 1024).toFixed(1)} KB</span>
            </div>
          ) : (
            <div className="drop-hint">
              <span className="drop-icon">⬆</span>
              <span>Drop DOCX / PDF / XLS / XLSX / CSV here</span>
              <span className="drop-sub">Word Tables · PDF Reports · Cleo Matrix · Simple In/Out</span>
            </div>
          )}
        </div>

        <div className="salary-row">
          <label>Monthly Gross Salary (₹) <span className="optional">optional</span></label>
          <input
            type="number" placeholder="e.g. 25000"
            value={salary} onChange={(e) => setSalary(e.target.value)}
            className="salary-input"
          />
        </div>

        {error && <div className="error-msg">{error}</div>}

        <button
          className={`upload-btn ${loading ? 'loading' : ''}`}
          onClick={handleUpload} disabled={loading}
        >
          {loading ? <><span className="spinner" /> Processing…</> : '⚡ Process Attendance'}
        </button>
      </div>

      {/* Previous uploads history */}
      {uploads && uploads.length > 0 && (
        <div className="history-panel">
          <div className="history-title">📁 Previous Uploads</div>
          <div className="history-list">
            {uploads.map(u => (
              <div key={u.id} className="history-item" onClick={() => onSelectHistory(u.id)}>
                <div className="history-item-info">
                  <div className="history-item-name">{u.file_name}</div>
                  <div className="history-item-meta">
                    {u.period_from ? `${u.period_from} → ${u.period_to}` : 'No period'}
                    {' · '}{u.employee_count} employees · {u.uploaded_at}
                  </div>
                </div>
                <button
                  className="history-delete-btn"
                  title="Delete Upload"
                  onClick={(e) => {
                    e.stopPropagation();
                    onDeleteHistory(u.id);
                  }}
                >
                  🗑
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ─── Summary Cards ────────────────────────────────────────────────────────────
function SummaryCards({ data }) {
  const fmt = data.format_detected || '';
  const fmtLabel = {
    cleo_matrix:      '🏥 Cleo Matrix',
    total_punches_csv:'📊 Total Punches CSV',
    simple_inout:     '📋 Simple In/Out',
    docx:             '📄 Word Table (DOCX)',
    pdf:              '📕 PDF Report',
    adaptive_smart:   '🧠 Adaptive Smart Parser',
  }[fmt] || fmt;

  const cards = [
    { label: 'Employees',     value: data.employees_processed,  color: '#3b82f6' },
    { label: 'Records Saved', value: data.records_created,      color: '#00d4aa' },
    { label: 'Period',        value: data.period_from ? `${data.period_from} → ${data.period_to}` : '—', color: '#8b5cf6', small: true },
    { label: 'Format',        value: fmtLabel,                   color: '#f59e0b', small: true },
  ];
  return (
    <div className="summary-cards">
      {cards.map(c => (
        <div key={c.label} className="s-card" style={{ '--accent-c': c.color }}>
          <div className="s-value" style={{ fontSize: c.small ? 13 : 28 }}>{c.value}</div>
          <div className="s-label">{c.label}</div>
        </div>
      ))}
    </div>
  );
}

// ─── Summary Table ────────────────────────────────────────────────────────────
function SummaryTable({ summaries, onSelectEmployee }) {
  const [sortKey, setSortKey] = useState('employee_name');
  const [sortDir, setSortDir] = useState(1);
  const [search, setSearch]   = useState('');

  const toggle = (key) => {
    if (sortKey === key) setSortDir(d => -d);
    else { setSortKey(key); setSortDir(1); }
  };

  const rows = [...summaries]
    .filter(s => s.employee_name?.toLowerCase().includes(search.toLowerCase()) ||
                 s.employee_no?.toLowerCase().includes(search.toLowerCase()))
    .sort((a, b) => {
      const av = a[sortKey] ?? ''; const bv = b[sortKey] ?? '';
      return av < bv ? -sortDir : av > bv ? sortDir : 0;
    });

  const th = (key, label, title='') => (
    <th onClick={() => toggle(key)} className="sortable" title={title}>
      {label} {sortKey === key ? (sortDir === 1 ? '↑' : '↓') : ''}
    </th>
  );

  return (
    <div className="table-section">
      <div className="table-header">
        <h2>Monthly Summary</h2>
        <input
          className="search-input" placeholder="Search employee…"
          value={search} onChange={e => setSearch(e.target.value)}
        />
      </div>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              {th('employee_no',        'No.')}
              {th('employee_name',      'Employee')}
              {th('days_present',       'Present')}
              {th('days_satisfied',     '✓ Sat.')}
              {th('days_unsatisfied',   '~ Unsat.')}
              {th('days_missing_logout','? Miss.')}
              {th('days_pl',            'PL')}
              {th('days_sl',            'SL')}
              {th('days_upl',           'UPL')}
              {th('days_half_day',      'HD')}
              {th('days_holiday',       'Hol.')}
              {th('total_billable_hrs', 'Bill.Hrs')}
              {th('total_overtime_hrs', 'OT Hrs')}
              {th('net_salary',         'Net Salary')}
              {th('salary_status',      'Status')}
              <th>Detail</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(s => (
              <tr key={s.id}>
                <td className="mono">{s.employee_no}</td>
                <td className="name-cell">{s.employee_name}</td>
                <td className="mono center">{s.days_present}</td>
                <td className="mono center satisfied">{s.days_satisfied}</td>
                <td className="mono center warn">{s.days_unsatisfied}</td>
                <td className="mono center purple">{s.days_missing_logout}</td>
                <td className="mono center accent2">{s.days_pl || 0}</td>
                <td className="mono center" style={{color:'#06b6d4'}}>{s.days_sl || 0}</td>
                <td className="mono center" style={{color:'#f97316'}}>{s.days_upl || 0}</td>
                <td className="mono center" style={{color:'#a855f7'}}>{s.days_half_day || 0}</td>
                <td className="mono center" style={{color:'#64748b'}}>{s.days_holiday || 0}</td>
                <td className="mono center">{Number(s.total_billable_hrs).toFixed(1)}</td>
                <td className="mono center accent2">{Number(s.total_overtime_hrs).toFixed(1)}</td>
                <td className="mono right">
                  {s.net_salary > 0
                    ? `₹ ${Number(s.net_salary).toLocaleString('en-IN', { minimumFractionDigits: 2 })}`
                    : '—'}
                </td>
                <td><Badge status={s.salary_status} /></td>
                <td>
                  <button
                    className="detail-btn"
                    onClick={() => onSelectEmployee(s.employee)}
                  >View →</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ─── Session Chips (multiple punches display) ─────────────────────────────────
function SessionChips({ sessions, rawPunches }) {
  if (!sessions || sessions.length === 0) {
    if (rawPunches && rawPunches.length > 0) {
      return (
        <div className="punch-chips">
          {rawPunches.map((p, i) => (
            <span key={i} className="punch-chip single">{p}</span>
          ))}
        </div>
      );
    }
    return <span className="muted-dash">—</span>;
  }
  return (
    <div className="session-chips">
      {sessions.map((s, i) => (
        <div key={i} className="session-chip">
          <span className="s-in">{s.in}</span>
          <span className="s-arrow">→</span>
          <span className="s-out">{s.out || '?'}</span>
          <span className="s-dur">{Math.floor(s.duration_mins / 60)}h{String(s.duration_mins % 60).padStart(2,'0')}m</span>
        </div>
      ))}
    </div>
  );
}

// ─── Attendance Grid ──────────────────────────────────────────────────────────
function AttendanceGrid({ uploadId, preselectedEmployeeId }) {
  const [records, setRecords]     = useState(null);
  const [employees, setEmployees] = useState([]);
  const [selected, setSelected]   = useState(preselectedEmployeeId || null);
  const [loading, setLoading]     = useState(false);
  const [expandedRow, setExpandedRow] = useState(null);

  useEffect(() => {
    if (!uploadId) return;
    setLoading(true);
    Promise.all([
      axios.get(`${API}/records/?upload_id=${uploadId}`),
      axios.get(`${API}/employees/?upload_id=${uploadId}`),
    ]).then(([rRes, eRes]) => {
      setRecords(rRes.data);
      setEmployees(eRes.data);
      if (!preselectedEmployeeId && eRes.data.length > 0) {
        setSelected(eRes.data[0].id);
      }
    }).finally(() => setLoading(false));
  }, [uploadId]);

  useEffect(() => {
    if (preselectedEmployeeId) setSelected(preselectedEmployeeId);
  }, [preselectedEmployeeId]);

  if (loading) return <div className="loading-msg">Loading attendance records…</div>;
  if (!records) return null;

  const empRecords = (selected
    ? records.filter(r => r.employee === selected)
    : []).sort((a, b) => new Date(a.date) - new Date(b.date));

  const selectedEmp = employees.find(e => e.id === selected);

  // Stats bar
  const statCounts = empRecords.reduce((acc, r) => {
    acc[r.status] = (acc[r.status] || 0) + 1;
    return acc;
  }, {});
  const totalBill = empRecords.reduce((s, r) => s + Number(r.billable_hours || 0), 0);

  return (
    <div className="table-section">
      <div className="table-header">
        <h2>Day-by-Day Attendance {selectedEmp ? `— ${selectedEmp.name}` : ''}</h2>
        <select
          className="search-input"
          value={selected || ''}
          onChange={e => { setSelected(Number(e.target.value)); setExpandedRow(null); }}
        >
          {employees.map(e => (
            <option key={e.id} value={e.id}>{e.name}</option>
          ))}
        </select>
      </div>

      {/* Mini stats bar */}
      <div className="mini-stats">
        {Object.entries(statCounts).map(([st, cnt]) => {
          const m = STATUS_META[st] || { label: st, color: '#64748b' };
          return (
            <span key={st} className="mini-stat" style={{ color: m.color }}>
              <span className="mini-stat-val">{cnt}</span>
              <span className="mini-stat-lbl">{m.label}</span>
            </span>
          );
        })}
        <span className="mini-stat" style={{ color: '#00d4aa' }}>
          <span className="mini-stat-val">{totalBill.toFixed(1)}h</span>
          <span className="mini-stat-lbl">Bill. Hrs</span>
        </span>
      </div>

      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Date</th>
              <th>Day</th>
              <th>Punches / Sessions</th>
              <th>Login</th>
              <th>Logout</th>
              <th>Sessions</th>
              <th>Bill.Hrs</th>
              <th>OT Hrs</th>
              <th>Break</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {empRecords.map(r => {
              const sessions   = r.sessions_json || [];
              const rawPunches = typeof r.raw_punches === 'string'
                ? r.raw_punches.split(/[\n,]+/).map(p => p.trim()).filter(Boolean)
                : (r.raw_punches || []);
              const isExpanded = expandedRow === r.id;
              return (
                <React.Fragment key={r.id}>
                  <tr
                    className={`${r.status === 'absent' ? 'row-absent' : ''} ${r.status === 'holiday' ? 'row-holiday' : ''} clickable-row`}
                    onClick={() => setExpandedRow(isExpanded ? null : r.id)}
                  >
                    <td className="mono">{r.date}</td>
                    <td className="mono center">{r.day_of_week}</td>
                    <td>
                      <SessionChips sessions={sessions} rawPunches={rawPunches} />
                    </td>
                    <td className="mono center satisfied">{r.login_time  || '—'}</td>
                    <td className="mono center warn">{r.logout_time || '—'}</td>
                    <td className="mono center">{sessions.length || (rawPunches.length > 0 ? rawPunches.length : '—')}</td>
                    <td className="mono center">{Number(r.billable_hours).toFixed(2)}</td>
                    <td className="mono center accent2">{Number(r.overtime_hours).toFixed(2)}</td>
                    <td className="mono center">{r.break_deducted_mins > 0 ? `${r.break_deducted_mins}m` : '—'}</td>
                    <td><Badge status={r.status} /></td>
                  </tr>
                  {isExpanded && sessions.length > 0 && (
                    <tr className="expanded-row">
                      <td colSpan={10}>
                        <div className="expanded-content">
                          <strong>Sessions Detail</strong>
                          <div className="expanded-sessions">
                            {sessions.map((s, i) => (
                              <div key={i} className="expanded-session">
                                <span className="es-num">#{i + 1}</span>
                                <span className="es-in">IN {s.in}</span>
                                <span className="es-out">OUT {s.out || 'Missing'}</span>
                                <span className="es-dur">
                                  {Math.floor(s.duration_mins / 60)}h {s.duration_mins % 60}m
                                </span>
                              </div>
                            ))}
                          </div>
                          {rawPunches.length > 0 && (
                            <div className="raw-punches">
                              All punches: {rawPunches.join(' · ')}
                            </div>
                          )}
                        </div>
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ─── Main Dashboard ────────────────────────────────────────────────────────────
function Dashboard({ result, onReset, onUploadNew, onDelete }) {
  const [selectedEmployee, setSelectedEmployee] = useState(null);

  return (
    <div className="dashboard">
      <div className="dash-topbar">
        <div className="dash-title">
          <span className="hero-badge">PAYROLL AI</span>
          <span>{result.file_name}</span>
          {result.period_from && (
            <span className="period-badge">
              {result.period_from} → {result.period_to}
            </span>
          )}
        </div>
        <div className="topbar-actions">
          <button className="reset-btn" onClick={onUploadNew}>↩ Upload New File</button>
          <button className="reset-btn history-btn" onClick={onReset}>📁 History</button>
          <button className="reset-btn delete-btn" onClick={() => onDelete(result.upload_id)} style={{ backgroundColor: '#ef444415', borderColor: '#ef444455', color: '#f87171' }}>🗑 Delete</button>
        </div>
      </div>

      <SummaryCards data={result} />
      <SummaryTable
        summaries={result.summaries}
        onSelectEmployee={(empId) => setSelectedEmployee(empId)}
      />
      <AttendanceGrid
        uploadId={result.upload_id}
        preselectedEmployeeId={selectedEmployee}
      />

      {result.errors?.length > 0 && (
        <div className="errors-box">
          <h3>⚠ Parse Warnings</h3>
          {result.errors.map((e, i) => <p key={i}>{e}</p>)}
        </div>
      )}
    </div>
  );
}

// ─── Root App ─────────────────────────────────────────────────────────────────
export default function App() {
  const [result,  setResult]  = useState(null);
  const [uploads, setUploads] = useState([]);
  const [view,    setView]    = useState('upload'); // 'upload' | 'dashboard'

  // Load upload history on mount
  useEffect(() => {
    axios.get(`${API}/uploads/`)
      .then(r => setUploads(r.data))
      .catch(() => {});
  }, []);

  const handleResult = (data) => {
    setResult(data);
    setView('dashboard');
    // Refresh history
    axios.get(`${API}/uploads/`)
      .then(r => setUploads(r.data))
      .catch(() => {});
  };

  const handleSelectHistory = async (uploadId) => {
    try {
      const res = await axios.get(`${API}/uploads/${uploadId}/dashboard/`);
      setResult(res.data);
      setView('dashboard');
    } catch (e) {
      alert('Could not load historical upload.');
    }
  };

  const handleDeleteUpload = async (uploadId) => {
    if (!window.confirm("Are you sure you want to delete this upload? This will permanently delete all associated attendance records and monthly summaries.")) {
      return;
    }
    try {
      await axios.delete(`${API}/uploads/${uploadId}/dashboard/`);
      // Refresh uploads history
      const r = await axios.get(`${API}/uploads/`);
      setUploads(r.data);
      // Reset view to upload screen if the active upload is deleted
      if (result && result.upload_id === uploadId) {
        setResult(null);
        setView('upload');
      }
    } catch (e) {
      alert('Failed to delete upload.');
    }
  };

  return (
    <div className="app">
      {view === 'upload' ? (
        <UploadPanel
          onResult={handleResult}
          uploads={uploads}
          onSelectHistory={handleSelectHistory}
          onDeleteHistory={handleDeleteUpload}
        />
      ) : (
        <Dashboard
          result={result}
          onReset={() => setView('upload')}
          onUploadNew={() => { setResult(null); setView('upload'); }}
          onDelete={handleDeleteUpload}
        />
      )}
    </div>
  );
}